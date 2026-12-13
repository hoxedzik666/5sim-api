"""Bounded file stock and buyer-key PGP encryption helpers (ADR-009)."""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from typing import Any

from app.common.errors import ApiError

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ENCRYPTED_FILE_BYTES = MAX_FILE_BYTES * 2
MAX_RECIPIENT_KEY_BYTES = 64 * 1024
GPG_TIMEOUT_SECONDS = 10
_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


def _invalid(field: str, code: str) -> ApiError:
    return ApiError("validation_error", "Validation failed", 422, fields={field: code})


def safe_filename(value: str | None) -> str:
    """Return a short ASCII filename safe for a Content-Disposition header."""
    name = (value or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _SAFE_FILENAME.sub("_", name).strip("._-")[:120]
    return name or "file"


def stock_payload(data: bytes, filename: str) -> dict[str, Any]:
    if not data:
        raise _invalid("file", "required")
    if len(data) > MAX_FILE_BYTES:
        raise _invalid("file", "too_large")
    return {"file_b64": base64.b64encode(data).decode("ascii"),
            "file_name": safe_filename(filename), "file_size": len(data)}


def validate_recipient_public_key(public_key: str) -> str:
    from app.services.shop import pgp_public_key_info

    key = (public_key or "").strip().replace("\r\n", "\n").replace("\r", "\n")
    if not key:
        raise _invalid("recipient_public_key", "required")
    if len(key.encode("utf-8")) > MAX_RECIPIENT_KEY_BYTES:
        raise _invalid("recipient_public_key", "too_long")
    try:
        pgp_public_key_info(key)
    except ValueError as exc:
        raise _invalid("recipient_public_key", str(exc)) from None
    return key


def encrypt_for_recipient(data: bytes, public_key: str) -> tuple[bytes, str]:
    """Require both the buyer's private key and a random passphrase to decrypt the file."""
    key = validate_recipient_public_key(public_key)
    if not data:
        raise _invalid("file", "required")
    if len(data) > MAX_FILE_BYTES:
        raise _invalid("file", "too_large")

    binary = shutil.which("gpg", path="/usr/bin:/bin")
    if binary is None:
        raise ApiError("file_encryption_unavailable", "File encryption is unavailable", 503)

    passphrase = secrets.token_urlsafe(24)

    # GnuPG's homedir, recipient file and passphrase pipe live only for this call. First encrypt
    # symmetrically, then wrap that ciphertext to the buyer's public key; plaintext stays on stdin.
    try:
        with tempfile.TemporaryDirectory(prefix="hub-pgp-") as temp_dir:
            os.chmod(temp_dir, 0o700)
            home = os.path.join(temp_dir, "gnupg")
            os.mkdir(home, 0o700)
            recipient_path = os.path.join(temp_dir, "recipient.asc")
            with open(recipient_path, "w", encoding="utf-8") as recipient_file:
                recipient_file.write(key + "\n")
            os.chmod(recipient_path, 0o600)
            passphrase_read, passphrase_write = os.pipe()
            try:
                os.write(passphrase_write, passphrase.encode("ascii") + b"\n")
                os.close(passphrase_write)
                passphrase_write = -1
                symmetric = subprocess.run(  # noqa: S603 - fixed GnuPG binary, argv list, no shell; file bytes go on stdin
                    [binary, "--no-options", "--no-tty", "--batch", "--yes", "--no-auto-key-retrieve",
                     "--pinentry-mode", "loopback", "--no-symkey-cache", "--passphrase-fd", str(passphrase_read),
                     "--homedir", home, "--armor", "--cipher-algo", "AES256", "--output", "-", "--symmetric"],
                    input=data,
                    capture_output=True,
                    timeout=GPG_TIMEOUT_SECONDS,
                    check=False,
                    env={"HOME": home, "GNUPGHOME": home, "PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                    pass_fds=(passphrase_read,),
                )
            finally:
                if passphrase_read >= 0:
                    os.close(passphrase_read)
                if passphrase_write >= 0:
                    os.close(passphrase_write)
            if symmetric.returncode != 0 or not symmetric.stdout:
                raise ApiError("file_encryption_failed", "File encryption failed", 503)
            wrapped = subprocess.run(  # noqa: S603 - fixed GnuPG binary, argv list, no shell; ciphertext goes on stdin
                [binary, "--no-options", "--no-tty", "--batch", "--yes", "--no-auto-key-retrieve",
                 "--homedir", home, "--trust-model", "always", "--armor", "--output", "-",
                 "--encrypt", "--recipient-file", recipient_path],
                input=symmetric.stdout,
                capture_output=True,
                timeout=GPG_TIMEOUT_SECONDS,
                check=False,
                env={"HOME": home, "GNUPGHOME": home, "PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            )
            if wrapped.returncode != 0 or not wrapped.stdout:
                # Do not expose GnuPG diagnostics (which can include buyer key material).
                raise _invalid("recipient_public_key", "invalid_pgp_key")
            return wrapped.stdout, passphrase
    except subprocess.TimeoutExpired:
        raise ApiError("file_encryption_timeout", "File encryption timed out", 503) from None
    except OSError:
        raise ApiError("file_encryption_unavailable", "File encryption is unavailable", 503) from None


def ciphertext_payload(ciphertext: bytes, source: dict[str, Any], passphrase: str) -> dict[str, Any]:
    """Serialize PGP output for Fernet storage on a delivery link."""
    if not ciphertext or len(ciphertext) > MAX_ENCRYPTED_FILE_BYTES:
        raise ApiError("file_encryption_failed", "Encrypted file size is outside the supported limit", 503)
    return {"ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            "file_name": safe_filename(str(source.get("file_name") or "file")),
            "file_size": int(source.get("file_size") or 0), "passphrase": passphrase}


def stock_bytes(payload: dict[str, Any]) -> bytes:
    try:
        encoded = str(payload["file_b64"])
        if len(encoded) > ((MAX_FILE_BYTES + 2) // 3) * 4:
            raise ValueError("too_large")
        data = base64.b64decode(encoded, validate=True)
    except (KeyError, ValueError, TypeError):
        raise ApiError("stock_corrupt", "The stored file is unavailable", 409) from None
    if not data or len(data) > MAX_FILE_BYTES:
        raise ApiError("stock_corrupt", "The stored file is unavailable", 409)
    return data


def buyer_metadata(ciphertext_payload_value: dict[str, Any]) -> dict[str, Any]:
    """Buyer-facing name, size and passphrase; never include PGP ciphertext here."""
    return {"file_name": safe_filename(str(ciphertext_payload_value.get("file_name") or "file")) + ".asc",
            "file_size": int(ciphertext_payload_value.get("file_size") or 0),
            "password": str(ciphertext_payload_value.get("passphrase") or "")}


def ciphertext_bytes(ciphertext_payload_value: dict[str, Any]) -> tuple[bytes, str]:
    try:
        encoded = str(ciphertext_payload_value["ciphertext_b64"])
        if len(encoded) > ((MAX_ENCRYPTED_FILE_BYTES + 2) // 3) * 4:
            raise ValueError("too_large")
        data = base64.b64decode(encoded, validate=True)
        filename = safe_filename(str(ciphertext_payload_value.get("file_name") or "file")) + ".asc"
    except (KeyError, ValueError, TypeError):
        raise ApiError("file_delivery_corrupt", "The encrypted file is unavailable", 410) from None
    if not data:
        raise ApiError("file_delivery_corrupt", "The encrypted file is unavailable", 410)
    return data, filename


def encode_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
