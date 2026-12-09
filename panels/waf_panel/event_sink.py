"""`python -m panels.waf_panel.event_sink`: moves gateway stream entries into waf-db.

- Consumer group `sink` on `waf:events` (field `e`) and `waf:payloads` (field `p`), created with
  `XGROUP CREATE ... $ MKSTREAM` (contract section 4).
- Batches of up to 500 entries (`XREADGROUP ... BLOCK 2000`); entries left pending by a crashed
  consumer are taken over with `XAUTOCLAIM` after 60 s idle.
- Every entry is validated (`eventschema`); invalid ones are dropped and counted by reason, never
  logged with their content. Events are inserted idempotently (`stream_id` unique), payloads are
  upserted, `ip_reputation` is upserted from the events actually inserted. The batch is committed,
  then all its ids (valid or dropped) are XACKed.
- Retention every hour (D5): events older than 30 days are deleted; client IPs of events older than
  7 days are truncated to /24 (IPv4) or /48 (IPv6); payload excerpts and IPs are cleared/truncated
  7 days after the payload was last seen and the row deleted after 30 days; idle `ip_reputation`
  rows (30 days without a signal) are deleted.
- Stream trimming every 30 s: each stream is cut (`XTRIM MINID ~`) below the oldest entry any consumer
  group still needs - the lowest pending id (`XPENDING`), or the last delivered id when nothing is
  pending. Without it the streams only shrink at the gateway's MAXLEN, which is far more than
  waf-redis' `maxmemory` holds (load test F1).
- The heartbeat file is touched every cycle. Info logs carry counts only.
"""

from __future__ import annotations

import logging
import os
import socket
import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import sqlalchemy as sa
from redis.exceptions import ResponseError
from sqlalchemy.dialects.postgresql import insert as pg_insert

from panels.common.redisconn import make_redis
from panels.common.worker import Loop
from panels.config import ConfigError, load_config
from panels.waf_panel.eventschema import parse_event, parse_payload
from panels.waf_panel.models import Event, IpReputation, Payload

log = logging.getLogger("panels.waf_panel.event_sink")
GROUP = "sink"
STREAMS = {"waf:events": b"e", "waf:payloads": b"p"}
BATCH = 500
BLOCK_MS = 2000
CLAIM_IDLE_MS = 60_000
RETENTION_EVERY_S = 3600
TRIM_EVERY_S = 30
EVENTS_DAYS = 30
FULL_IP_DAYS = 7
PAYLOAD_EXCERPT_DAYS = 7
PAYLOAD_DAYS = 30
IPREP_IDLE_DAYS = 30
DELETE_CHUNK = 5000
MAX_SIGNALS = 16

EV, PL, IR = Event.__table__, Payload.__table__, IpReputation.__table__


def _field(d: Any, key: str) -> Any:
    """XINFO/XPENDING replies come keyed by str or bytes depending on the client parser."""
    if not isinstance(d, dict):
        return None
    return d.get(key, d.get(key.encode()))


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _parse_id(value: Any) -> tuple[int, int] | None:
    text = value.decode() if isinstance(value, bytes) else value
    if not isinstance(text, str):
        return None
    ms, sep, seq = text.partition("-")
    if not sep or not ms.isdigit() or not seq.isdigit():
        return None
    return int(ms), int(seq)


def _s(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


class Sink:
    def __init__(self, engine: sa.engine.Engine, redis_client: Any, consumer: str,
                 clock: Callable[[], float] = time.time, block_ms: int = BLOCK_MS) -> None:
        self.engine, self.redis, self.consumer, self.clock, self.block_ms = engine, redis_client, consumer, clock, block_ms
        self.counts: Counter[str] = Counter()
        self.last_retention = 0.0
        self.last_report = 0.0
        self.last_trim = 0.0

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), tz=timezone.utc)

    def ensure_groups(self) -> None:
        for stream in STREAMS:
            try:
                self.redis.xgroup_create(stream, GROUP, id="$", mkstream=True)
            except ResponseError as exc:
                if "BUSYGROUP" not in str(exc):
                    raise

    # ── reading ──────────────────────────────────────────────────────────────────────────────────
    def _claim(self) -> list[tuple[str, list[tuple[bytes, dict]]]]:
        out = []
        for stream in STREAMS:
            res = self.redis.xautoclaim(stream, GROUP, self.consumer, CLAIM_IDLE_MS, start_id="0-0", count=BATCH)
            entries = res[1] if isinstance(res, (list, tuple)) and len(res) > 1 else []
            entries = [(eid, fields) for eid, fields in entries if fields is not None]
            if entries:
                out.append((stream, entries))
        return out

    def _read(self) -> list[tuple[str, list[tuple[bytes, dict]]]]:
        res = self.redis.xreadgroup(GROUP, self.consumer, dict.fromkeys(STREAMS, ">"), count=BATCH, block=self.block_ms)
        return [(_s(stream), entries) for stream, entries in (res or [])]

    # ── processing ───────────────────────────────────────────────────────────────────────────────
    def handle(self, batches: list[tuple[str, list[tuple[bytes, dict]]]]) -> int:
        now = self.now()
        events: list[dict[str, Any]] = []
        payloads: dict[str, dict[str, Any]] = {}
        acks: dict[str, list[Any]] = {}
        for stream, entries in batches:
            field = STREAMS.get(stream)
            for eid, fields in entries:
                acks.setdefault(stream, []).append(eid)
                raw = (fields or {}).get(field) if field else None
                if raw is None and fields:
                    raw = fields.get(_s(field)) if field else None
                if stream == "waf:events":
                    row, reason = parse_event(raw, now)
                    if row is None:
                        self.counts[f"event_dropped_{reason}"] += 1
                        continue
                    row["stream_id"] = _s(eid)
                    events.append(row)
                else:
                    prow, reason = parse_payload(raw, now)
                    if prow is None:
                        self.counts[f"payload_dropped_{reason}"] += 1
                        continue
                    payloads[prow["id"]] = prow  # newest entry per id wins within the batch
        with self.engine.begin() as conn:
            inserted: list[dict[str, Any]] = []
            if events:
                done: set[str] = set()
                for start in range(0, len(events), 100):
                    res = conn.execute(pg_insert(EV).values(events[start:start + 100])
                                       .on_conflict_do_nothing(index_elements=["stream_id"]).returning(EV.c.stream_id))
                    done |= {r[0] for r in res}
                inserted = [e for e in events if e["stream_id"] in done]
                self.counts["events_inserted"] += len(inserted)
                self.counts["events_duplicate"] += len(events) - len(inserted)
            if payloads:
                self._upsert_payloads(conn, list(payloads.values()))
                self.counts["payloads_upserted"] += len(payloads)
            if inserted:
                self._upsert_reputation(conn, inserted)
        for stream, ids in acks.items():
            self.redis.xack(stream, GROUP, *ids)
        return sum(len(v) for v in acks.values())

    @staticmethod
    def _upsert_payloads(conn: sa.engine.Connection, rows: list[dict[str, Any]]) -> None:
        stmt = pg_insert(PL).values(rows)
        ex = stmt.excluded
        conn.execute(stmt.on_conflict_do_update(
            index_elements=["id"],
            set_={
                "rule": ex.rule, "category": ex.category, "target": ex.target, "app": ex.app, "stage": ex.stage,
                "first_seen": sa.func.least(PL.c.first_seen, ex.first_seen),
                "last_seen": sa.func.greatest(PL.c.last_seen, ex.last_seen),
                "count": sa.func.greatest(PL.c.count, ex.count),
                "excerpt_b64": sa.func.coalesce(ex.excerpt_b64, PL.c.excerpt_b64),
                "display": sa.func.coalesce(ex.display, PL.c.display),
                "ips": ex.ips,
                "minimized": sa.false(),
            },
        ))

    @staticmethod
    def _upsert_reputation(conn: sa.engine.Connection, events: list[dict[str, Any]]) -> None:
        agg: dict[str, dict[str, Any]] = {}
        for e in events:
            notable = (e["signals"] or e["rule_ids"] or e["action"] in {"deceive", "block", "challenge"}
                       or (e["rep_state"] not in (None, "clean")))
            if not notable:
                continue
            a = agg.setdefault(e["client_ip"], {
                "ip": e["client_ip"], "first_seen": e["ts"], "last_seen": e["ts"], "score": 0.0, "state": "clean",
                "signals": [], "country": None, "app_last": None, "decoys_served": 0, "events": 0,
            })
            a["first_seen"] = min(a["first_seen"], e["ts"])
            if e["ts"] >= a["last_seen"]:
                a["last_seen"] = e["ts"]
                if e["rep_score"] is not None:
                    a["score"], a["state"] = e["rep_score"], e["rep_state"]
                a["country"] = e["country"] or a["country"]
                a["app_last"] = e["app"] or a["app_last"]
            for s in e["signals"]:
                if s not in a["signals"] and len(a["signals"]) < MAX_SIGNALS:
                    a["signals"].append(s)
            a["decoys_served"] += 1 if e["action"] == "deceive" else 0
            a["events"] += 1
        if not agg:
            return
        stmt = pg_insert(IR).values(list(agg.values()))
        ex = stmt.excluded
        newer = ex.last_seen >= IR.c.last_seen
        conn.execute(stmt.on_conflict_do_update(
            index_elements=["ip"],
            set_={
                "first_seen": sa.func.least(IR.c.first_seen, ex.first_seen),
                "last_seen": sa.func.greatest(IR.c.last_seen, ex.last_seen),
                "score": sa.case((newer, ex.score), else_=IR.c.score),
                "state": sa.case((newer, ex.state), else_=IR.c.state),
                "signals": sa.literal_column(
                    "(SELECT coalesce(array_agg(s), '{}') FROM (SELECT DISTINCT unnest("
                    "ip_reputation.signals || excluded.signals) AS s LIMIT 16) AS u)"
                ),
                "country": sa.func.coalesce(ex.country, IR.c.country),
                "app_last": sa.func.coalesce(ex.app_last, IR.c.app_last),
                "decoys_served": IR.c.decoys_served + ex.decoys_served,
                "events": IR.c.events + ex.events,
            },
        ))

    # ── stream trimming (load test F1) ───────────────────────────────────────────────────────────
    def trim(self) -> dict[str, int]:
        """Drop stream entries every consumer group is done with; never an entry still pending."""
        out: dict[str, int] = {}
        for stream in STREAMS:
            try:
                floor = self._trim_floor(stream)
                if floor is None:
                    continue
                # LIMIT 0: no cap on the work of one call (the implicit cap for "~" is 100 x node size, about
                # 10000 entries, which a flood can outrun at one call per 30 s).
                out[stream] = int(self.redis.xtrim(stream, minid=f"{floor[0]}-{floor[1]}", approximate=True,
                                                   limit=0) or 0)
            except ResponseError as exc:  # stream missing, NOGROUP race, or an ACL without XPENDING yet
                self.counts[f"trim_error_{type(exc).__name__}"] += 1
        return out

    def _trim_floor(self, stream: str) -> tuple[int, int] | None:
        """Lowest id any group still needs; None = trim nothing (no groups, nothing delivered, unreadable)."""
        try:
            groups = self.redis.xinfo_groups(stream)
        except ResponseError:  # stream does not exist (yet)
            return None
        floor: tuple[int, int] | None = None
        for g in groups or []:
            name = _field(g, "name")
            if name is None:
                return None
            if _int(_field(g, "pending")) > 0:
                cand = _parse_id(_field(self.redis.xpending(stream, name), "min"))
            else:
                cand = _parse_id(_field(g, "last-delivered-id"))
            if cand is None or cand == (0, 0):  # unreadable or nothing delivered: keep everything
                return None
            floor = cand if floor is None else min(floor, cand)
        return floor

    # ── retention (D5) ───────────────────────────────────────────────────────────────────────────
    def retention(self) -> dict[str, int]:
        now = self.now()
        out: Counter[str] = Counter()
        cutoff_events = now - timedelta(days=EVENTS_DAYS)
        cutoff_ip = now - timedelta(days=FULL_IP_DAYS)
        while True:
            with self.engine.begin() as conn:
                n = conn.execute(sa.text(
                    "DELETE FROM waf.events WHERE id IN (SELECT id FROM waf.events WHERE ts < :c LIMIT :n)"
                ), {"c": cutoff_events, "n": DELETE_CHUNK}).rowcount
            out["events_deleted"] += n
            if n < DELETE_CHUNK:
                break
        while True:
            with self.engine.begin() as conn:
                n = conn.execute(sa.text(
                    "UPDATE waf.events SET client_ip = "
                    "network(set_masklen(client_ip, CASE family(client_ip) WHEN 4 THEN 24 ELSE 48 END))::inet "
                    "WHERE id IN (SELECT id FROM waf.events WHERE ts < :c AND client_ip IS NOT NULL "
                    "AND masklen(client_ip) = CASE family(client_ip) WHEN 4 THEN 32 ELSE 128 END LIMIT :n)"
                ), {"c": cutoff_ip, "n": DELETE_CHUNK}).rowcount
            out["event_ips_truncated"] += n
            if n < DELETE_CHUNK:
                break
        with self.engine.begin() as conn:
            out["payloads_minimized"] += conn.execute(sa.text(
                "UPDATE waf.payloads SET excerpt_b64 = NULL, display = NULL, minimized = true, "
                "ips = ARRAY(SELECT DISTINCT network(set_masklen(x, CASE family(x) WHEN 4 THEN 24 ELSE 48 END))::inet "
                "FROM unnest(ips) AS x) WHERE last_seen < :c AND NOT minimized"
            ), {"c": now - timedelta(days=PAYLOAD_EXCERPT_DAYS)}).rowcount
            out["payloads_deleted"] += conn.execute(
                sa.text("DELETE FROM waf.payloads WHERE last_seen < :c"), {"c": now - timedelta(days=PAYLOAD_DAYS)}
            ).rowcount
            out["ip_reputation_deleted"] += conn.execute(
                sa.text("DELETE FROM waf.ip_reputation WHERE last_seen < :c"), {"c": now - timedelta(days=IPREP_IDLE_DAYS)}
            ).rowcount
        return dict(out)

    # ── one cycle ────────────────────────────────────────────────────────────────────────────────
    def run_once(self) -> bool:
        clock = self.clock()
        if clock - self.last_retention >= RETENTION_EVERY_S:
            self.last_retention = clock
            stats = self.retention()
            log.info("retention: %s", ", ".join(f"{k}={v}" for k, v in sorted(stats.items())) or "nothing")
        if clock - self.last_trim >= TRIM_EVERY_S:
            self.last_trim = clock
            for stream, n in self.trim().items():
                if n:
                    self.counts[f"trimmed_{stream.split(':', 1)[1]}"] += n
        batches = self._claim() or self._read()
        handled = self.handle(batches) if batches else 0
        if clock - self.last_report >= 60 and self.counts:
            self.last_report = clock
            log.info("sink counts: %s", ", ".join(f"{k}={v}" for k, v in sorted(self.counts.items())))
        return handled >= BATCH


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_config(required=("DB_PASSWORD", "REDIS_PASSWORD"))
    except ConfigError as exc:
        log.error("configuration: %s", exc)
        return 2
    redis_client = make_redis(cfg)
    if redis_client is None:
        log.error("configuration: REDIS_HOST is required")
        return 2
    engine = sa.create_engine(cfg.database_url(), pool_pre_ping=True, pool_size=2)
    sink = Sink(engine, redis_client, consumer=f"{socket.gethostname()}-{os.getpid()}")
    loop = Loop("event-sink", cfg.heartbeat_file, 0.5, log)
    groups_ready = False

    def step() -> bool:
        nonlocal groups_ready
        if not groups_ready:
            sink.ensure_groups()
            groups_ready = True
        return sink.run_once()

    log.info("event sink started")
    loop.run(step)
    engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
