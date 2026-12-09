"""Publisher: envelope per contract section 5, verifies with the .pub file, serial monotonic, re-sign,
restore, refusal of unauthorised weakening requests, key tool output."""

from __future__ import annotations

import base64
import json
import os
import stat

import sqlalchemy as sa

from panels.tests.test_classify import base_doc
from panels.waf_panel import keys, snapshot
from panels.waf_panel.models import AuditEvent, ConfigVersion, PublishedSnapshot, PublishRequest
from panels.waf_panel.publisher import Publisher

KEY_ID = "k2026test"
T0 = 1_900_000_000


def _keys(tmp_path):
    pem, pub = keys.generate(tmp_path / "keys", KEY_ID)
    priv = snapshot.load_private_key(pem.read_bytes())
    pubkey = snapshot.parse_public_key_line(pub.read_text())
    return priv, {KEY_ID: pubkey}, pem, pub


def _version(conn, doc, parent=None):
    return conn.execute(sa.insert(ConfigVersion.__table__).values(
        created_by_label="test", parent_id=parent, apps=doc["apps"], rules=doc["rules"], settings=doc["settings"],
        weakening=True, changes=[]).returning(ConfigVersion.__table__.c.id)).scalar_one()


def _request(conn, version_id, stepup=True):
    return conn.execute(sa.insert(PublishRequest.__table__).values(
        requested_by_label="owner@example.test", config_version_id=version_id, weakening=True, stepup=stepup,
        changes=[]).returning(PublishRequest.__table__.c.id)).scalar_one()


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def test_keys_generate_files(tmp_path, capsys):
    rc = keys.main(["generate", "--out-dir", str(tmp_path / "k"), "--key-id", KEY_ID])
    out = capsys.readouterr().out.split()
    assert rc == 0 and out == [str(tmp_path / "k" / f"{KEY_ID}.pem"), str(tmp_path / "k" / f"{KEY_ID}.pub")]
    pem, pub = tmp_path / "k" / f"{KEY_ID}.pem", tmp_path / "k" / f"{KEY_ID}.pub"
    assert stat.S_IMODE(os.stat(pem).st_mode) == 0o600
    assert "PRIVATE KEY" in pem.read_text() and "PRIVATE" not in "".join(out)
    line = pub.read_text()
    assert line.endswith("\n") and line.count("\n") == 1 and len(base64.b64decode(line.strip())) == 32
    assert keys.main(["generate", "--out-dir", str(tmp_path / "k"), "--key-id", KEY_ID]) == 1  # no overwrite


def test_canonical_bytes_and_envelope(tmp_path):
    priv, pubs, _, _ = _keys(tmp_path)
    snap = snapshot.build_snapshot(base_doc(), serial=5, issued_at=T0, key_id=KEY_ID, version_label="cv1")
    env_bytes, body = snapshot.sign(snap, priv, KEY_ID)
    assert body == json.dumps(snap, sort_keys=True, separators=(",", ":")).encode()
    env = json.loads(env_bytes)
    assert set(env) == {"v", "key_id", "snapshot_b64", "sig_b64"} and env["v"] == 1 and env["key_id"] == KEY_ID
    assert base64.b64decode(env["snapshot_b64"]) == body
    assert set(snap) == {"serial", "issued_at", "expires_at", "key_id", "apps", "rules", "settings"}
    assert snap["expires_at"] - snap["issued_at"] == 72 * 3600
    assert set(snap["settings"]) == {"under_attack", "tarpit", "ip_allow", "ip_clear", "global_ratelimit", "payload_ttl"}
    out = snapshot.verify_envelope(env_bytes, pubs, now=T0)
    assert out["serial"] == 5
    tampered = dict(env, snapshot_b64=base64.b64encode(body.replace(b'"tarpit":true', b'"tarpit":false')).decode())
    try:
        snapshot.verify_envelope(json.dumps(tampered), pubs, now=T0)
        raise AssertionError("tampered snapshot verified")
    except snapshot.SnapshotError as exc:
        assert str(exc) == "bad_signature"


def test_publish_flow_serials_and_resign(engine, clean, redis_client, tmp_path):
    priv, pubs, _, _ = _keys(tmp_path)
    clock = Clock(T0)
    pub = Publisher(engine, redis_client, priv, KEY_ID, clock=clock)
    assert pub.run_once() is None  # nothing published, nothing pending
    with engine.begin() as conn:
        v1 = _version(conn, base_doc())
        _request(conn, v1)
    assert pub.run_once() == "published"
    s1 = snapshot.verify_envelope(redis_client.get(snapshot.REDIS_KEY), pubs, now=T0)
    assert s1["serial"] >= T0 and s1["apps"]["version"] == f"cv{v1}"

    # a second publish within the same second still gets a strictly larger serial
    doc2 = base_doc()
    doc2["settings"]["under_attack"] = True
    with engine.begin() as conn:
        v2 = _version(conn, doc2, v1)
        _request(conn, v2, stepup=False)  # tightening: no step-up needed
    assert pub.run_once() == "published"
    s2 = snapshot.verify_envelope(redis_client.get(snapshot.REDIS_KEY), pubs, now=T0, last_serial=s1["serial"])
    assert s2["serial"] == s1["serial"] + 1 and s2["settings"]["under_attack"] is True

    assert pub.run_once() is None  # nothing to do
    clock.t = T0 + 24 * 3600
    assert pub.run_once() == "resign"
    s3 = snapshot.verify_envelope(redis_client.get(snapshot.REDIS_KEY), pubs, now=clock.t, last_serial=s2["serial"])
    assert s3["apps"]["version"] == f"cv{v2}" and s3["expires_at"] == clock.t + 72 * 3600

    redis_client.delete(snapshot.REDIS_KEY)  # e.g. Redis restarted without persistence
    clock.t += 10
    assert pub.run_once() == "restore"
    s4 = snapshot.verify_envelope(redis_client.get(snapshot.REDIS_KEY), pubs, now=clock.t, last_serial=s3["serial"])
    assert s4["serial"] > s3["serial"]

    with engine.connect() as conn:
        serials = conn.execute(sa.select(PublishedSnapshot.__table__.c.serial).order_by(
            PublishedSnapshot.__table__.c.created_at, PublishedSnapshot.__table__.c.serial)).scalars().all()
        assert serials == sorted(serials) and len(set(serials)) == 4
        reqs = conn.execute(sa.select(PublishRequest.__table__.c.status, PublishRequest.__table__.c.serial)
                            .order_by(PublishRequest.__table__.c.id)).all()
        assert [r[0] for r in reqs] == ["published", "published"] and reqs[1][1] == s2["serial"]
        actions = conn.execute(sa.select(AuditEvent.__table__.c.action).order_by(AuditEvent.__table__.c.id)).scalars().all()
        assert actions == ["config.published", "config.published", "config.resigned", "config.restored"]


def test_weakening_request_without_stepup_is_refused(engine, clean, redis_client, tmp_path):
    priv, _, _, _ = _keys(tmp_path)
    pub = Publisher(engine, redis_client, priv, KEY_ID, clock=Clock(T0))
    with engine.begin() as conn:
        v1 = _version(conn, base_doc())
        _request(conn, v1, stepup=False)  # first publish is weakening by definition
    assert pub.run_once() == "failed"
    assert redis_client.get(snapshot.REDIS_KEY) is None
    with engine.connect() as conn:
        row = conn.execute(sa.select(PublishRequest.__table__)).one()
        assert row.status == "failed" and row.error_code == "stepup_missing"


def test_older_pending_requests_are_superseded(engine, clean, redis_client, tmp_path):
    priv, pubs, _, _ = _keys(tmp_path)
    pub = Publisher(engine, redis_client, priv, KEY_ID, clock=Clock(T0))
    with engine.begin() as conn:
        v1 = _version(conn, base_doc())
        _request(conn, v1)
        v2 = _version(conn, base_doc(), v1)
        _request(conn, v2)
    assert pub.run_once() == "published"
    with engine.connect() as conn:
        statuses = conn.execute(sa.select(PublishRequest.__table__.c.status).order_by(PublishRequest.__table__.c.id)).scalars().all()
    assert statuses == ["superseded", "published"]
    assert snapshot.verify_envelope(redis_client.get(snapshot.REDIS_KEY), pubs, now=T0)["apps"]["version"] == f"cv{v2}"


def test_redis_serial_is_a_floor(engine, clean, redis_client, tmp_path):
    priv, pubs, _, _ = _keys(tmp_path)
    future = snapshot.build_snapshot(base_doc(), serial=T0 + 500, issued_at=T0, key_id=KEY_ID, version_label="x")
    redis_client.set(snapshot.REDIS_KEY, snapshot.sign(future, priv, KEY_ID)[0])
    pub = Publisher(engine, redis_client, priv, KEY_ID, clock=Clock(T0))
    with engine.begin() as conn:
        _request(conn, _version(conn, base_doc()))
    assert pub.run_once() == "published"
    assert snapshot.verify_envelope(redis_client.get(snapshot.REDIS_KEY), pubs, now=T0)["serial"] == T0 + 501


def test_restore_when_envelope_body_or_key_differs_at_same_serial(engine, clean, redis_client, tmp_path):
    """Live test D4: an envelope with the current serial but another body or key id is restored."""
    priv, pubs, _, _ = _keys(tmp_path)
    clock = Clock(T0)
    pub = Publisher(engine, redis_client, priv, KEY_ID, clock=clock)
    with engine.begin() as conn:
        _request(conn, _version(conn, base_doc()))
    assert pub.run_once() == "published"
    good = redis_client.get(snapshot.REDIS_KEY)
    serial = snapshot.verify_envelope(good, pubs, now=T0)["serial"]
    assert pub.run_once() is None  # untouched envelope: nothing to do

    # Same serial, forged key id (signed by an attacker key the gateway does not know).
    evil_pem, _ = keys.generate(tmp_path / "evil", "evil")
    evil = snapshot.load_private_key(evil_pem.read_bytes())
    forged = snapshot.build_snapshot(base_doc(), serial=serial, issued_at=T0, key_id="evil", version_label="x")
    redis_client.set(snapshot.REDIS_KEY, snapshot.sign(forged, evil, "evil")[0])
    clock.t += 5
    assert pub.run_once() == "restore"
    restored = snapshot.verify_envelope(redis_client.get(snapshot.REDIS_KEY), pubs, now=clock.t, last_serial=serial)
    assert restored["key_id"] == KEY_ID

    # Same serial and key id, different body (signature no longer matches).
    current = json.loads(redis_client.get(snapshot.REDIS_KEY))
    body = json.loads(base64.b64decode(current["snapshot_b64"]))
    body["settings"]["tarpit"] = not body["settings"]["tarpit"]
    current["snapshot_b64"] = base64.b64encode(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).decode()
    redis_client.set(snapshot.REDIS_KEY, json.dumps(current))
    clock.t += 5
    assert pub.run_once() == "restore"
    assert snapshot.verify_envelope(redis_client.get(snapshot.REDIS_KEY), pubs, now=clock.t)["serial"] > restored["serial"]


def test_read_envelope_identity_garbage():
    assert snapshot.read_envelope_identity(None) == (None, None, None)
    assert snapshot.read_envelope_identity(b"{not json") == (None, None, None)
    assert snapshot.read_envelope_identity(json.dumps({"snapshot_b64": "!!"})) == (None, None, None)
    assert snapshot.read_envelope_identity(json.dumps(["x"])) == (None, None, None)
