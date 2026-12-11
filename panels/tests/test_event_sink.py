"""Event sink: consumer group, validation/drops, inserts, upserts, XACK, redelivery, retention (D5)."""

from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa

from panels.waf_panel.event_sink import Sink
from panels.waf_panel.eventschema import parse_event, parse_payload
from panels.waf_panel.models import Event, IpReputation, Payload

NOW = time.time()
EV, PL, IR = Event.__table__, Payload.__table__, IpReputation.__table__


def event(**over):
    e = {"schema": 2, "ts": NOW, "request_id": "abc123", "client_ip": "203.0.113.9", "host": "shop.example.com",
         "method": "GET", "path": "/.env", "mode": "deceive", "action": "deceive", "recommended": "block", "score": 20,
         "score_total": 20, "ruleset_version": "2026.12.07-2", "ratelimited": False, "skipped": [],
         "matches": [{"id": "WAF-1401", "category": "honeypot", "score": 20, "stage": "validated", "target": "uri"}],
         "app": "hub", "deception_profile": "honeypot-env", "reputation": {"score": 160, "state": "confirmed"},
         "payload_ids": ["a91f03c2"], "country": "NL", "cf_ray": "8c1-AMS", "signals": ["honeypot", "scanner"]}
    e.update(over)
    return e


def payload(**over):
    p = {"id": "a91f03c2", "rule": "WAF-1001", "category": "sqli", "target": "args:q", "app": "hub", "stage": "validated",
         "first": NOW - 60, "last": NOW, "count": 3, "excerpt_b64": base64.b64encode(b"1' UNION SELECT 1-- -").decode(),
         "display": "1' UNION SELECT 1-- -", "ips": ["203.0.113.9", "2001:db8:1:2::5"]}
    p.update(over)
    return p


def now():
    return datetime.fromtimestamp(NOW, tz=timezone.utc)


def test_parse_event_schema_1_and_2():
    v1 = {k: v for k, v in event().items() if k not in {"app", "deception_profile", "reputation", "payload_ids", "country",
                                                       "cf_ray", "signals"}}
    v1.update(schema=1, action="log", mode="monitor")
    row, err = parse_event(json.dumps(v1), now())
    assert err is None and row["schema"] == 1 and row["rule_ids"] == ["WAF-1401"]
    row, err = parse_event(json.dumps(event()), now())
    assert err is None and row["rep_state"] == "confirmed" and row["signals"] == ["honeypot", "scanner"]


def test_parse_event_rejects_bad_input():
    cases = {
        "unknown_field": event(cookie="x"),
        "schema": event(schema=3),
        "action": event(schema=1, action="deceive", app=None) | {},
        "client_ip": event(client_ip="999.1.1.1"),
        "path": event(path="/x?token=abc"),
        "field_format": event(method="get"),
        "signals": event(signals=["Bad Signal"]),
        "matches": event(matches=[{"id": "X-1", "category": "sqli", "score": 1, "stage": "validated", "target": "uri"}]),
    }
    for reason, e in cases.items():
        if reason == "action":
            e = {k: v for k, v in e.items() if k not in {"app", "deception_profile", "reputation", "payload_ids",
                                                         "country", "cf_ray", "signals"}}
        row, err = parse_event(json.dumps(e), now())
        assert row is None, reason
    assert parse_event("x" * 20000, now())[1] == "oversize"
    assert parse_event("{not json", now())[1] == "not_json"
    assert parse_event(json.dumps(event(host="a\x00b")), now())[0] is None
    row, _ = parse_event(json.dumps(event(ts=NOW + 10 * 86400)), now())
    assert row["ts"] == now()  # far-future timestamps are replaced by the receive time


def test_parse_payload_minimisation():
    row, err = parse_payload(json.dumps(payload(stage="experimental")), now())
    assert err is None and row["excerpt_b64"] is None and row["display"] is None
    assert parse_payload(json.dumps(payload(excerpt_b64=base64.b64encode(b"x" * 300).decode())), now())[0] is None
    assert parse_payload(json.dumps(payload(extra=1)), now())[1] == "unknown_field"


def test_sink_moves_entries_and_acks(engine, clean, redis_client):
    sink = Sink(engine, redis_client, consumer="t1", block_ms=10)
    sink.ensure_groups()
    sink.ensure_groups()  # BUSYGROUP is tolerated
    redis_client.xadd("waf:events", {"e": json.dumps(event())})
    redis_client.xadd("waf:events", {"e": json.dumps(event(client_ip="198.51.100.4", action="allow", matches=[],
                                                          signals=[], reputation={"score": 0, "state": "clean"}))})
    redis_client.xadd("waf:events", {"e": json.dumps(event(cookie="secret"))})  # dropped
    redis_client.xadd("waf:events", {"x": "no field"})                           # dropped
    redis_client.xadd("waf:payloads", {"p": json.dumps(payload())})
    sink.run_once()
    with engine.connect() as conn:
        rows = conn.execute(sa.select(EV.c.client_ip, EV.c.action, EV.c.rule_ids, EV.c.signals).order_by(EV.c.id)).all()
        assert [(str(r[0]), r[1]) for r in rows] == [("203.0.113.9", "deceive"), ("198.51.100.4", "allow")]
        rep = conn.execute(sa.select(IR)).all()
        assert len(rep) == 1 and str(rep[0].ip) == "203.0.113.9" and rep[0].state == "confirmed"
        assert rep[0].decoys_served == 1 and set(rep[0].signals) == {"honeypot", "scanner"}
        p = conn.execute(sa.select(PL)).one()
        assert p.count == 3 and p.display.startswith("1' UNION") and len(p.ips) == 2
    assert sink.counts["events_inserted"] == 2
    assert sink.counts["event_dropped_unknown_field"] == 1 and sink.counts["event_dropped_missing"] == 1
    for stream in ("waf:events", "waf:payloads"):
        assert redis_client.xpending(stream, "sink")["pending"] == 0

    # second batch: payload count update, reputation accumulates
    redis_client.xadd("waf:payloads", {"p": json.dumps(payload(count=9, last=NOW + 5, excerpt_b64=None, display=None))})
    redis_client.xadd("waf:events", {"e": json.dumps(event(ts=NOW + 5, signals=["404-burst"]))})
    sink.run_once()
    with engine.connect() as conn:
        p = conn.execute(sa.select(PL)).one()
        assert p.count == 9 and p.display is not None  # excerpt kept when an update carries none
        rep = conn.execute(sa.select(IR)).one()
        assert rep.events == 2 and rep.decoys_served == 2 and "404-burst" in rep.signals


def test_redelivery_is_idempotent(engine, clean, redis_client):
    crashed = Sink(engine, redis_client, consumer="crashed", block_ms=10)
    crashed.ensure_groups()
    redis_client.xadd("waf:events", {"e": json.dumps(event())})
    batches = crashed._read()  # read but never acknowledged (consumer died)
    assert batches and redis_client.xpending("waf:events", "sink")["pending"] == 1
    crashed.handle(batches)  # rows written, then pretend the XACK was lost
    redis_client.xclaim("waf:events", "sink", "crashed", 0, [batches[0][1][0][0]])  # still pending
    import panels.waf_panel.event_sink as es

    old = es.CLAIM_IDLE_MS
    es.CLAIM_IDLE_MS = 0
    try:
        other = Sink(engine, redis_client, consumer="other", block_ms=10)
        other.last_retention = time.time()
        redis_client.xadd("waf:events", {"e": json.dumps(event(request_id="second"))})
        # put the first entry back into the PEL of `crashed`
        redis_client.xreadgroup("sink", "crashed", {"waf:events": ">"}, count=1)
        other.run_once()
        other.run_once()
    finally:
        es.CLAIM_IDLE_MS = old
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(EV)).scalar() == 2
    assert redis_client.xpending("waf:events", "sink")["pending"] == 0


def test_retention(engine, clean, redis_client):
    t = now()
    with engine.begin() as conn:
        def ev(sid, age_days, ip):
            conn.execute(sa.insert(EV).values(stream_id=sid, ts=t - timedelta(days=age_days), schema=2, client_ip=ip,
                                              mode="deceive", action="deceive"))
        ev("1-0", 31, "203.0.113.1")
        ev("2-0", 8, "203.0.113.77")
        ev("3-0", 8, "2001:db8:1:2:3::9")
        ev("4-0", 1, "203.0.113.88")
        for pid, age in (("aaaaaaaa", 8), ("bbbbbbbb", 1), ("cccccccc", 31)):
            conn.execute(sa.insert(PL).values(id=pid, rule="WAF-1001", category="sqli", target="args", app="hub",
                                              stage="validated", first_seen=t - timedelta(days=age),
                                              last_seen=t - timedelta(days=age), count=1, excerpt_b64="eA==", display="x",
                                              ips=["203.0.113.5", "2001:db8:1:2::7"]))
        for ip, age in (("198.51.100.1", 31), ("198.51.100.2", 2)):
            conn.execute(sa.insert(IR).values(ip=ip, first_seen=t - timedelta(days=age), last_seen=t - timedelta(days=age)))
    stats = Sink(engine, redis_client, consumer="r", clock=lambda: NOW).retention()
    assert stats == {"events_deleted": 1, "event_ips_truncated": 2, "payloads_minimized": 2, "payloads_deleted": 1,
                     "ip_reputation_deleted": 1}
    with engine.connect() as conn:
        ips = dict(conn.execute(sa.select(EV.c.stream_id, EV.c.client_ip)).all())
        assert set(ips) == {"2-0", "3-0", "4-0"}
        assert str(ips["2-0"]) == "203.0.113.0/24" and str(ips["3-0"]) == "2001:db8:1::/48"
        assert str(ips["4-0"]) == "203.0.113.88"
        p = conn.execute(sa.select(PL).where(PL.c.id == "aaaaaaaa")).one()
        assert p.excerpt_b64 is None and p.display is None and p.minimized
        assert sorted(str(x) for x in p.ips) == ["2001:db8:1::/48", "203.0.113.0/24"]
        fresh = conn.execute(sa.select(PL).where(PL.c.id == "bbbbbbbb")).one()
        assert fresh.display == "x"
        assert [str(r[0]) for r in conn.execute(sa.select(IR.c.ip))] == ["198.51.100.2"]
    again = Sink(engine, redis_client, consumer="r", clock=lambda: NOW).retention()
    assert again["event_ips_truncated"] == 0 and again["payloads_minimized"] == 0


def test_trim_keeps_pending_and_drops_acked(engine, clean, redis_client):
    """Load test F1: the sink trims the streams below the oldest entry any group still needs."""
    sink = Sink(engine, redis_client, consumer="t1", block_ms=10)
    sink.ensure_groups()
    for i in range(300):
        redis_client.xadd("waf:events", {"e": json.dumps(event(request_id=f"r{i}"))})
    sink.handle(sink._read())  # consumed and acked
    # a crashed consumer leaves entries pending: they must survive trimming
    for i in range(300, 310):
        redis_client.xadd("waf:events", {"e": json.dumps(event(request_id=f"r{i}"))})
    stuck = redis_client.xreadgroup("sink", "crashed", {"waf:events": ">"}, count=10)
    stuck_ids = [eid for eid, _ in stuck[0][1]]
    for i in range(310, 320):
        redis_client.xadd("waf:events", {"e": json.dumps(event(request_id=f"r{i}"))})

    assert redis_client.xlen("waf:events") == 320
    calls = []
    real_xtrim = redis_client.xtrim
    redis_client.xtrim = lambda *a, **kw: calls.append(kw) or real_xtrim(*a, **kw)
    sink.trim()
    redis_client.xtrim = real_xtrim
    ev_call = next(c for c in calls if c.get("minid"))
    floor = stuck_ids[0].decode() if isinstance(stuck_ids[0], bytes) else stuck_ids[0]
    assert ev_call["minid"] == floor, "floor = oldest pending entry"
    assert ev_call["limit"] == 0 and ev_call["approximate"] is True
    # XTRIM MINID ~ trims whole radix-tree nodes, so some acked entries may stay; pending ones always stay
    left = [eid for eid, _ in redis_client.xrange("waf:events")]
    assert set(stuck_ids) <= set(left)
    assert len(left) < 320, "300 acked entries span several nodes: at least one node must go"
    sink.trim()  # idempotent
    assert set(stuck_ids) <= {eid for eid, _ in redis_client.xrange("waf:events")}


def test_trim_exact_floor_and_missing_stream(engine, clean, redis_client):
    sink = Sink(engine, redis_client, consumer="t1", block_ms=10)
    assert sink.trim() == {}  # no streams yet: nothing to do, no error
    sink.ensure_groups()
    ids = [redis_client.xadd("waf:events", {"e": json.dumps(event(request_id=f"r{i}"))}) for i in range(5)]
    assert sink.trim().get("waf:events", 0) == 0  # nothing delivered yet: last-delivered-id is "$" at creation
    sink.handle(sink._read())
    calls = []
    real_xtrim = redis_client.xtrim
    redis_client.xtrim = lambda *a, **kw: calls.append(kw) or real_xtrim(*a, **kw)
    sink.trim()
    redis_client.xtrim = real_xtrim
    last = ids[4].decode() if isinstance(ids[4], bytes) else ids[4]
    assert [c["minid"] for c in calls] == [last], "nothing pending: floor = last delivered id"
    assert last.encode() in [e if isinstance(e, bytes) else e.encode() for e, _ in redis_client.xrange("waf:events")]
    assert "trimmed_events" not in sink.counts  # zero counts are not recorded
