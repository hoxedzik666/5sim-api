"""`python -m panels.waf_panel.publisher`: signs config snapshots into Redis (contract section 5, D4).

Each cycle (every 5 s), in one database transaction under an advisory lock:

1. Pending publish requests: older ones are marked `superseded` (every version contains its
   predecessors), the newest is re-validated and re-classified against the published version; a
   weakening diff without the step-up flag is refused (`stepup_missing`), defence in depth for the
   panel's own check. Then the snapshot is signed and written.
2. Otherwise the last published version is re-signed with a new serial when the snapshot is 24 h
   old (`resign`) or when Redis does not hold the serial the database recorded (`restore`, e.g.
   Redis restarted without persistence).

Serial = max(last database serial + 1, serial currently in Redis + 1, now in epoch seconds): strictly
increasing, and still increasing after the database volume is recreated. Every snapshot is stored in
`waf.published_snapshots` and audited (`config.published|resigned|restored|publish_failed`, actor
`publisher`). Redis is written last, just before the commit. The heartbeat file is touched every
cycle. Logs carry serials, version ids and error codes only, never the snapshot or the key.
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from panels.common.redisconn import make_redis
from panels.common.worker import Loop
from panels.config import ConfigError, load_config
from panels.waf_panel import snapshot as snap
from panels.waf_panel.classify import classify
from panels.waf_panel.configdoc import validate_doc
from panels.waf_panel.models import AuditEvent, ConfigVersion, PublishedSnapshot, PublishRequest

log = logging.getLogger("panels.waf_panel.publisher")
LOCK_ID = 0x77616670756231  # "wafpub1"
INTERVAL_S = 5.0

CV = ConfigVersion.__table__
PR = PublishRequest.__table__
PS = PublishedSnapshot.__table__
AU = AuditEvent.__table__


def _dt(epoch: int) -> datetime:
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


class Publisher:
    def __init__(self, engine: sa.engine.Engine, redis_client: Any, private_key: Ed25519PrivateKey, key_id: str,
                 clock: Callable[[], float] = time.time) -> None:
        self.engine, self.redis, self.key, self.key_id, self.clock = engine, redis_client, private_key, key_id, clock

    # ── helpers ──────────────────────────────────────────────────────────────────────────────────
    @staticmethod
    def _doc(row: Any) -> dict[str, Any]:
        return {"apps": row.apps, "rules": row.rules, "settings": row.settings}

    @staticmethod
    def _audit(conn: sa.engine.Connection, action: str, target: str, after: dict[str, Any]) -> None:
        conn.execute(sa.insert(AU).values(actor_label="publisher", action=action, target=target, after=after))

    def _last_snapshot(self, conn: sa.engine.Connection) -> Any:
        return conn.execute(sa.select(PS).order_by(PS.c.serial.desc()).limit(1)).first()

    def _publish(self, conn: sa.engine.Connection, version: Any, reason: str, request_id: int | None,
                 now: int, redis_serial: int | None) -> int:
        last = conn.execute(sa.select(sa.func.max(PS.c.serial))).scalar() or 0
        serial = max(int(last) + 1, (redis_serial or 0) + 1, now)
        body = snap.build_snapshot(self._doc(version), serial=serial, issued_at=now, key_id=self.key_id,
                                   version_label=f"cv{version.id}")
        envelope, raw = snap.sign(body, self.key, self.key_id)
        conn.execute(sa.insert(PS).values(
            serial=serial, config_version_id=version.id, publish_request_id=request_id, reason=reason,
            key_id=self.key_id, issued_at=_dt(now), expires_at=_dt(body["expires_at"]), sha256=snap.sha256_hex(raw),
        ))
        action = {"publish": "config.published", "resign": "config.resigned", "restore": "config.restored"}[reason]
        self._audit(conn, action, f"snapshot:{serial}", {
            "serial": serial, "config_version": version.id, "key_id": self.key_id, "request": request_id,
            "expires_at": body["expires_at"],
        })
        self.redis.set(snap.REDIS_KEY, envelope)  # last step before the commit
        log.info("%s: serial %d, config version %d", reason, serial, version.id)
        return serial

    def _fail(self, conn: sa.engine.Connection, req: Any, code: str, now: int) -> str:
        conn.execute(sa.update(PR).where(PR.c.id == req.id).values(status="failed", error_code=code, processed_at=_dt(now)))
        self._audit(conn, "config.publish_failed", f"publish_request:{req.id}", {"error": code,
                                                                                 "config_version": req.config_version_id})
        log.warning("publish request %d failed: %s", req.id, code)
        return "failed"

    # ── one cycle ────────────────────────────────────────────────────────────────────────────────
    def run_once(self) -> str | None:
        now = int(self.clock())
        with self.engine.begin() as conn:
            conn.execute(sa.text("SELECT pg_advisory_xact_lock(:k)"), {"k": LOCK_ID})
            redis_serial, redis_key_id, redis_sha = snap.read_envelope_identity(self.redis.get(snap.REDIS_KEY))
            pending = conn.execute(sa.select(PR).where(PR.c.status == "pending").order_by(PR.c.id)).all()
            last = self._last_snapshot(conn)
            if pending:
                *older, req = pending
                for o in older:
                    conn.execute(sa.update(PR).where(PR.c.id == o.id).values(status="superseded", processed_at=_dt(now)))
                version = conn.execute(sa.select(CV).where(CV.c.id == req.config_version_id)).first()
                if version is None:
                    return self._fail(conn, req, "version_missing", now)
                doc = self._doc(version)
                if validate_doc(doc):
                    return self._fail(conn, req, "invalid_config", now)
                published = None
                if last is not None:
                    pv = conn.execute(sa.select(CV).where(CV.c.id == last.config_version_id)).first()
                    published = self._doc(pv) if pv is not None else None
                if classify(published, doc).weakening and not req.stepup:
                    return self._fail(conn, req, "stepup_missing", now)
                serial = self._publish(conn, version, "publish", req.id, now, redis_serial)
                conn.execute(sa.update(PR).where(PR.c.id == req.id).values(
                    status="published", serial=serial, processed_at=_dt(now)))
                return "published"
            if last is None:
                return None
            if redis_serial != last.serial or redis_key_id != last.key_id or redis_sha != last.sha256:
                reason = "restore"
            elif now - int(last.issued_at.timestamp()) >= snap.RESIGN_AFTER_S:
                reason = "resign"
            else:
                return None
            version = conn.execute(sa.select(CV).where(CV.c.id == last.config_version_id)).first()
            self._publish(conn, version, reason, None, now, redis_serial)
            return reason


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_config(required=("DB_PASSWORD", "REDIS_PASSWORD", "SIGNING_KEY"))
        if not cfg.waf_key_id:
            raise ConfigError("WAF_KEY_ID is required")
        if not cfg.signing_key_pem:
            raise ConfigError("SIGNING_KEY_FILE is required")
        key = snap.load_private_key(cfg.signing_key_pem)
    except (ConfigError, snap.SnapshotError) as exc:
        log.error("configuration: %s", exc)
        return 2
    redis_client = make_redis(cfg)
    if redis_client is None:
        log.error("configuration: REDIS_HOST is required")
        return 2
    engine = sa.create_engine(cfg.database_url(), pool_pre_ping=True, pool_size=2)
    publisher = Publisher(engine, redis_client, key, cfg.waf_key_id)
    log.info("publisher started (key id %s)", cfg.waf_key_id)
    Loop("publisher", cfg.heartbeat_file, INTERVAL_S, log).run(lambda: publisher.run_once() is not None)
    engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
