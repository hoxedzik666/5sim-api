"""PGP file delivery uses isolated GnuPG state and one ciphertext per buyer link."""
from __future__ import annotations

import os
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest

from app.extensions import db
from app.models import DeliveryLink, Product, StockItem
from app.services import delivery, file_delivery
from tests.test_delivery import buyer as buyer_client
from tests.test_delivery import claim, make_product, new_link


def _gpg_env(home: Path) -> dict[str, str]:
    return {"HOME": str(home), "GNUPGHOME": str(home), "PATH": "/usr/bin:/bin", "LC_ALL": "C"}


def _generate_key(gpg: str, home: Path, identity: str) -> str:
    home.mkdir(mode=0o700)
    os.chmod(home, 0o700)
    result = subprocess.run(  # noqa: S603 - fixed local GnuPG binary and arguments; generated test keys only
        [gpg, "--no-options", "--no-tty", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
         "--homedir", str(home), "--quick-generate-key", identity, "rsa2048", "encr", "0"],
        capture_output=True, check=False, env=_gpg_env(home), timeout=30,
    )
    assert result.returncode == 0
    exported = subprocess.run(  # noqa: S603 - fixed local GnuPG binary and arguments; generated test keys only
        [gpg, "--no-options", "--no-tty", "--batch", "--homedir", str(home), "--armor", "--export", identity],
        capture_output=True, check=False, env=_gpg_env(home), timeout=10,
    )
    assert exported.returncode == 0 and exported.stdout
    return exported.stdout.decode("ascii")


def _decrypt_with_passphrase(gpg: str, home: Path, ciphertext: bytes, passphrase: str) -> subprocess.CompletedProcess:
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, passphrase.encode("ascii") + b"\n")
        os.close(write_fd)
        write_fd = -1
        return subprocess.run(  # noqa: S603 - fixed local GnuPG binary and arguments; generated test keys only
            [gpg, "--no-options", "--no-tty", "--batch", "--pinentry-mode", "loopback",
             "--passphrase-fd", str(read_fd), "--homedir", str(home), "--output", "-", "--decrypt"],
            input=ciphertext, capture_output=True, check=False, env=_gpg_env(home), timeout=10,
            pass_fds=(read_fd,),
        )
    finally:
        os.close(read_fd)
        if write_fd >= 0:
            os.close(write_fd)


def test_gpg_file_ciphertext_needs_matching_private_key(tmp_path):
    gpg = shutil.which("gpg", path="/usr/bin:/bin")
    if gpg is None:
        pytest.skip("gpg is not installed")
    buyer_home = tmp_path / "buyer"
    other_home = tmp_path / "other"
    public_key = _generate_key(gpg, buyer_home, "buyer-file-test@example.invalid")
    _generate_key(gpg, other_home, "other-file-test@example.invalid")
    plaintext = b"private release fixture bytes"

    ciphertext, passphrase = file_delivery.encrypt_for_recipient(plaintext, public_key)
    assert plaintext not in ciphertext

    decrypted = subprocess.run(  # noqa: S603 - fixed local GnuPG binary and arguments; generated test keys only
        [gpg, "--no-options", "--no-tty", "--batch", "--homedir", str(buyer_home), "--output", "-", "--decrypt"],
        input=ciphertext, capture_output=True, check=False,
        env=_gpg_env(buyer_home), timeout=10,
    )
    wrong_recipient = subprocess.run(  # noqa: S603 - fixed local GnuPG binary and arguments; generated test keys only
        [gpg, "--no-options", "--no-tty", "--batch", "--homedir", str(other_home), "--output", "-", "--decrypt"],
        input=ciphertext, capture_output=True, check=False,
        env=_gpg_env(other_home), timeout=10,
    )
    assert decrypted.returncode == 0 and decrypted.stdout != plaintext
    assert wrong_recipient.returncode != 0 and plaintext not in wrong_recipient.stdout
    final = _decrypt_with_passphrase(gpg, buyer_home, decrypted.stdout, passphrase)
    wrong_passphrase = _decrypt_with_passphrase(gpg, buyer_home, decrypted.stdout, "wrong-passphrase")
    assert final.returncode == 0 and final.stdout == plaintext
    assert wrong_passphrase.returncode != 0 and plaintext not in wrong_passphrase.stdout


def test_shared_file_source_stays_available_and_each_link_gets_its_recipient_ciphertext(app, monkeypatch):
    monkeypatch.setattr(file_delivery, "validate_recipient_public_key", lambda key: key)
    monkeypatch.setattr(file_delivery, "encrypt_for_recipient",
                        lambda data, key: (b"pgp:" + key.encode("ascii") + b":" + data, f"pass-{key}"))

    with app.test_request_context():
        product = Product(name="Shared release", kind="file", bundle_mode="shared", is_active=True,
                          default_ttl_h=24, default_max_views=3)
        db.session.add(product)
        db.session.commit()
        item = delivery.add_file_stock(product, "release", file_delivery.stock_payload(b"source bytes", "release.bin"))
        db.session.commit()
        original_payload = item.payload_enc

        first, _ = delivery.create_link(product, recipient_public_key="buyer-a")
        second, _ = delivery.create_link(product, recipient_public_key="buyer-b")

        first_ciphertext, _ = file_delivery.ciphertext_bytes(delivery.link_file_payload(first))
        second_ciphertext, _ = file_delivery.ciphertext_bytes(delivery.link_file_payload(second))
        stored_item = db.session.get(StockItem, item.id)
        assert stored_item.status == "available" and stored_item.payload_enc == original_payload
        assert first.stock_item_id == second.stock_item_id == item.id
        assert first_ciphertext == b"pgp:buyer-a:source bytes"
        assert second_ciphertext == b"pgp:buyer-b:source bytes"
        assert first_ciphertext != second_ciphertext
        assert file_delivery.buyer_metadata(delivery.link_file_payload(first))["password"] == "pass-buyer-a"


def test_file_download_requires_claim_cookie_and_returns_only_pgp_ciphertext(app, admin, monkeypatch):
    from io import BytesIO

    product_id = make_product(app, kind="file", bundle_mode="pool")
    monkeypatch.setattr(file_delivery, "validate_recipient_public_key", lambda key: key)
    monkeypatch.setattr(file_delivery, "encrypt_for_recipient",
                        lambda data, key: (b"pgp:" + key.encode() + b":" + data, "test-passphrase"))
    uploaded = admin.post("/stock/new", data={
        "product_id": str(product_id), "label": "release",
        "file": (BytesIO(b"original release bytes"), "release.zip"),
    }, content_type="multipart/form-data")
    assert uploaded.status_code == 302
    stock_id = uploaded.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
    revealed = admin.post(f"/stock/{stock_id}/reveal")
    assert revealed.status_code == 200
    assert b"Metadane pliku" in revealed.data and b"release.zip" in revealed.data
    assert b"original release bytes" not in revealed.data

    link_id, token = new_link(admin, product_id, recipient_public_key="buyer-a")
    buyer = buyer_client(app)
    denied = buyer.get(f"/d/{token}/file")
    assert denied.status_code == 404
    claim_resp = claim(buyer, token)
    assert claim_resp.status_code == 303
    downloaded = buyer.get(f"/d/{token}/file")
    assert downloaded.status_code == 200
    assert downloaded.mimetype == "application/pgp-encrypted"
    assert downloaded.headers["Cache-Control"] == "no-store"
    assert downloaded.headers["Content-Disposition"] == 'attachment; filename="release.zip.asc"'
    assert downloaded.data == b"pgp:buyer-a:original release bytes"
    buyer_page = buyer.get(f"/d/{token}")
    assert b"test-passphrase" in buyer_page.data
    assert buyer_page.headers["Cache-Control"] == "no-store"
    assert b"original release bytes" not in admin.get(f"/api/v1/links/{link_id}").data


def test_revoke_and_retention_purge_clear_file_ciphertext(app, monkeypatch):
    from app.jobs.core import now

    monkeypatch.setattr(file_delivery, "validate_recipient_public_key", lambda key: key)
    monkeypatch.setattr(file_delivery, "encrypt_for_recipient",
                        lambda data, key: (b"pgp:" + key.encode() + data, "test-passphrase"))
    with app.test_request_context():
        product = Product(name="File retention", kind="file", bundle_mode="pool", is_active=True,
                          default_ttl_h=24, default_max_views=3)
        db.session.add(product)
        db.session.commit()
        item = delivery.add_file_stock(product, "release", file_delivery.stock_payload(b"source", "release.bin"))
        db.session.commit()

        revoked, _ = delivery.create_link(product, recipient_public_key="buyer-a")
        assert revoked.file_enc
        delivery.revoke(revoked)
        db.session.refresh(revoked)
        db.session.refresh(item)
        assert revoked.file_enc == "" and revoked.token_enc == ""
        assert item.status == "available"

        delivered, _ = delivery.create_link(product, recipient_public_key="buyer-b")
        delivery.claim(delivered)
        past = now() - timedelta(days=30)
        db.session.execute(db.update(DeliveryLink).where(DeliveryLink.id == delivered.id)
                           .values(delivered_at=past))
        db.session.execute(db.update(StockItem).where(StockItem.id == item.id).values(purge_after=past))
        db.session.commit()

        assert delivery.purge_delivered() == {"stock_items": 1, "links": 1}
        db.session.refresh(delivered)
        assert delivered.file_enc == "" and delivered.token_enc == ""
        db.session.refresh(item)
        assert item.payload_enc == ""
