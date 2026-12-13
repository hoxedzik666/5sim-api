"""WAF panel pages: RBAC, config drafts with step-up, publishing, CSV exports, escaping, audit, grants."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from panels.tests.conftest import totp_code
from panels.tests.test_classify import base_doc
from panels.waf_panel.models import (
    AuditEvent,
    ConfigVersion,
    Event,
    IpReputation,
    Payload,
    PublishedSnapshot,
    PublishRequest,
)

NOW = datetime.now(timezone.utc)


def seed_config(engine, publish=False):
    doc = base_doc()
    with engine.begin() as conn:
        vid = conn.execute(sa.insert(ConfigVersion.__table__).values(
            created_by_label="test", apps=doc["apps"], rules=doc["rules"], settings=doc["settings"], weakening=True,
            changes=[]).returning(ConfigVersion.__table__.c.id)).scalar_one()
        if publish:
            conn.execute(sa.insert(PublishedSnapshot.__table__).values(
                serial=1, config_version_id=vid, reason="publish", key_id="k", issued_at=NOW,
                expires_at=NOW + timedelta(hours=72), sha256="0" * 64))
    return vid


def versions(engine):
    with engine.connect() as conn:
        return conn.execute(sa.select(ConfigVersion.__table__).order_by(ConfigVersion.__table__.c.id)).all()


def flashes(resp_follow):
    return resp_follow.get_data(as_text=True)


# ── RBAC ─────────────────────────────────────────────────────────────────────────────────────────
PAGES = {
    "/": "viewer", "/apps": "viewer", "/apps/hub": "viewer", "/rules": "viewer", "/events": "viewer",
    "/ips": "viewer", "/deception": "viewer", "/ddos": "viewer", "/config": "viewer", "/account": "viewer",
    "/audit": "operator", "/events/export.csv": "operator", "/rules/new": "operator",
    "/users": "owner", "/payloads": "owner",
}
RANK = {"viewer": 1, "operator": 2, "owner": 3}


@pytest.mark.parametrize("role", ["viewer", "operator", "owner"])
def test_rbac_per_page(app, engine, signed_in, role):
    seed_config(engine)
    b, _, _ = signed_in(role)
    for url, need in PAGES.items():
        code = b.get(url).status_code
        if RANK[role] >= RANK[need]:
            assert code in (200, 302) and code != 403, (role, url, code)
        else:
            assert code == 403, (role, url, code)


def test_anonymous_is_redirected_everywhere(app, make_user):
    from panels.tests.conftest import Browser

    make_user()  # with an owner present the panel is initialised, so guards redirect to /login (not /setup)
    b = Browser(app)
    for url in PAGES:
        r = b.get(url)
        assert r.status_code == 302 and r.headers["Location"].startswith("/login"), url


def test_navigation_is_grouped_and_keeps_role_restrictions(app, engine, signed_in):
    seed_config(engine)
    viewer, _, _ = signed_in("viewer")
    page = viewer.get("/")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert html.count('class="nav-group"') == 3
    assert 'href="/audit"' not in html and 'href="/users"' not in html and 'href="/payloads"' not in html

    owner, _, _ = signed_in("owner")
    owner_html = owner.get("/").get_data(as_text=True)
    assert 'href="/audit"' in owner_html and 'href="/users"' in owner_html and 'href="/payloads"' in owner_html


def test_every_route_has_a_role_guard(app):
    # The setup wizard is deliberately pre-auth (first-run only, behind the empty-users gate, the
    # one-time code and the mTLS client-cert gate), like auth.login.
    public = {"static", "healthz", "auth.login", "auth.totp", "auth.logout", "auth.set_lang",
              "setup.welcome", "setup.admin"}
    for rule in app.url_map.iter_rules():
        if rule.endpoint in public:
            continue
        view = app.view_functions[rule.endpoint]
        assert getattr(view, "required_role", None) in RANK, rule.endpoint


@pytest.mark.parametrize(("url", "role"), [
    ("/ddos/global", "operator"), ("/ips/clear", "operator"), ("/ips/allowlist", "owner"),
    ("/ips/export-cloudflare", "owner"), ("/config/publish", "operator"), ("/users/new", "owner"),
])
def test_mutations_need_role(app, engine, signed_in, url, role):
    seed_config(engine)
    b, _, _ = signed_in("viewer")
    assert b.post(url, {"ip": "203.0.113.9"}).status_code == 403
    if role == "owner":
        b2, _, _ = signed_in("operator")
        assert b2.post(url, {"ip": "203.0.113.9"}).status_code == 403


# ── drafts, step-up, publishing ──────────────────────────────────────────────────────────────────
LIMITS = {"limit_rps": "20", "limit_burst": "40", "limit_conn": "30", "limit_body_kb": "64", "ratelimit_profile": "cheap-429"}


def test_operator_tightening_is_saved(app, engine, signed_in):
    seed_config(engine)
    b, _, _ = signed_in("operator")
    r = b.post("/ddos/apps/hub", {**LIMITS, "limit_rps": "10"})
    assert r.status_code == 302
    rows = versions(engine)
    assert len(rows) == 2 and rows[-1].weakening is False and rows[-1].apps["apps"][0]["limits"]["rps"] == 10


def test_operator_cannot_weaken(app, engine, signed_in):
    seed_config(engine)
    b, _, _ = signed_in("operator")
    r = b.post("/ddos/apps/hub", {**LIMITS, "limit_rps": "200"}, follow_redirects=True)
    assert "only the owner" in r.get_data(as_text=True) or "tylko właściciel" in r.get_data(as_text=True)
    assert len(versions(engine)) == 1


def test_owner_weakening_needs_fresh_code(app, engine, signed_in):
    seed_config(engine)
    b, user, secret = signed_in("owner")  # login consumed step -1
    assert b.post("/ddos/apps/hub", {**LIMITS, "limit_rps": "200"}).status_code == 302
    assert len(versions(engine)) == 1  # refused without a code
    b.post("/ddos/apps/hub", {**LIMITS, "limit_rps": "200", "stepup_code": totp_code(secret, -1)})
    assert len(versions(engine)) == 1  # the login code cannot be replayed
    b.post("/ddos/apps/hub", {**LIMITS, "limit_rps": "200", "stepup_code": totp_code(secret, 0)})
    rows = versions(engine)
    assert len(rows) == 2 and rows[-1].weakening is True
    b.post("/ddos/apps/hub", {**LIMITS, "limit_rps": "300", "stepup_code": totp_code(secret, 0)})
    assert len(versions(engine)) == 2  # same code twice: refused
    with engine.connect() as conn:
        ev = conn.execute(sa.select(AuditEvent.__table__).where(AuditEvent.__table__.c.action == "ddos.app_limits")).one()
        assert ev.after["_stepup"] is True and ev.after["apps.hub.limits.rps"] == 200
        assert ev.client_cert_cn == "owner-laptop" and ev.request_id


def test_mode_downgrade_and_save_and_publish_with_one_code(app, engine, signed_in):
    seed_config(engine, publish=True)
    b, _, secret = signed_in("owner")
    form = {"hosts": "shop.example.com", "upstream": "hub_shop", "mode": "monitor", "public_paths": "/d/",
            "deny_paths": "/admin", "never_deceive": "/d/", "deception_profile": "soft-200",
            "ratelimit_profile": "cheap-429", "limit_rps": "20", "limit_burst": "40", "limit_conn": "30",
            "limit_body_kb": "64", "publish": "1", "stepup_code": totp_code(secret, 0)}
    assert b.post("/apps/hub", form).status_code == 302
    with engine.connect() as conn:
        req = conn.execute(sa.select(PublishRequest.__table__)).one()
        assert req.weakening and req.stepup and req.status == "pending"


def test_operator_can_publish_tightening_but_not_weakening(app, engine, signed_in):
    seed_config(engine, publish=True)
    op, _, _ = signed_in("operator")
    op.post("/ddos/global", {"under_attack": "1", "tarpit": "1"})
    assert op.post("/config/publish").status_code == 302
    with engine.connect() as conn:
        req = conn.execute(sa.select(PublishRequest.__table__)).one()
        assert req.weakening is False and req.stepup is False
    owner, _, secret = signed_in("owner")
    owner.post("/ddos/global", {"tarpit": "", "stepup_code": totp_code(secret, 0)})  # under_attack off + tarpit off
    op.post("/config/publish")
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(PublishRequest.__table__)).scalar() == 1


def test_clear_is_operator_and_allowlist_needs_stepup(app, engine, signed_in):
    seed_config(engine)
    op, _, _ = signed_in("operator")
    assert op.post("/ips/clear", {"ip": "203.0.113.9"}).status_code == 302
    rows = versions(engine)
    assert rows[-1].settings["ip_clear"][-1]["ip"] == "203.0.113.9" and rows[-1].weakening is False
    owner, _, secret = signed_in("owner")
    owner.post("/ips/allowlist", {"ip": "203.0.113.9"})
    assert len(versions(engine)) == 2
    owner.post("/ips/allowlist", {"ip": "10.1.2.3", "stepup_code": totp_code(secret, 0)})
    assert len(versions(engine)) == 2  # private address refused by the floors
    owner.post("/ips/allowlist", {"ip": "203.0.113.9", "stepup_code": totp_code(secret, 1)})
    rows = versions(engine)
    assert len(rows) == 3 and rows[-1].settings["ip_allow"] == ["203.0.113.9/32"]


def test_rule_promotion_needs_reviewer_owner_and_stepup(app, engine, signed_in):
    seed_config(engine)
    op, _, _ = signed_in("operator")
    op.post("/rules/WAF-1002/stage", {"stage": "validated", "reviewed_by": "alice"})
    assert len(versions(engine)) == 1
    owner, _, secret = signed_in("owner")
    owner.post("/rules/WAF-1002/stage", {"stage": "validated", "stepup_code": totp_code(secret, 0)})
    assert len(versions(engine)) == 1  # reviewer missing
    owner.post("/rules/WAF-1002/stage", {"stage": "validated", "reviewed_by": "alice", "stepup_code": totp_code(secret, 0)})
    rows = versions(engine)
    rule = next(r for r in rows[-1].rules["rules"] if r["id"] == "WAF-1002")
    assert rule["stage"] == "validated" and rule["reviewed_by"] == "alice"
    op.post("/rules/WAF-1002/stage", {"stage": "disabled"})  # weakening: refused for the operator
    assert len(versions(engine)) == 2


def test_fake_passwd_cannot_be_enabled(app, engine, signed_in):
    seed_config(engine)
    owner, _, secret = signed_in("owner")
    page = owner.get("/apps/hub").get_data(as_text=True)
    assert "fake-passwd" not in page and "fake_passwd" not in page


# ── exports ──────────────────────────────────────────────────────────────────────────────────────
def test_events_csv_is_redacted(app, engine, signed_in):
    with engine.begin() as conn:
        conn.execute(sa.insert(Event.__table__).values(
            stream_id="1-0", ts=NOW, schema=2, client_ip="203.0.113.9", host="shop.example.com", method="GET",
            path="=HYPERLINK(\"http://evil\")", mode="deceive", action="deceive", rule_ids=["WAF-1001"],
            payload_ids=["a91f03c2"]))
        conn.execute(sa.insert(Payload.__table__).values(
            id="a91f03c2", rule="WAF-1001", category="sqli", target="args", app="hub", stage="validated",
            first_seen=NOW, last_seen=NOW, count=1, excerpt_b64="eA==", display="UNION SELECT secret"))
    b, _, _ = signed_in("operator")
    r = b.get("/events/export.csv")
    assert r.status_code == 200 and r.mimetype == "text/csv"
    body = r.get_data(as_text=True)
    rows = list(csv.reader(io.StringIO(body)))
    assert "client_network" in rows[0] and not any("excerpt" in h or "payload" in h for h in rows[0])
    assert "203.0.113.0/24" in body and "203.0.113.9" not in body
    assert rows[1][4].startswith("'=")  # formula neutralised
    assert "UNION SELECT" not in body and "a91f03c2" not in body
    with engine.connect() as conn:
        assert conn.execute(sa.select(AuditEvent.__table__.c.action)).scalars().all()[-1] == "events.exported"


def test_cloudflare_export_lists_only_exportable(app, engine, signed_in):
    vid = seed_config(engine)
    doc = base_doc()
    # documentation ranges (203.0.113.0/24 ...) are not global, so globally routable samples are used here
    doc["settings"]["ip_allow"] = ["1.0.0.0/24"]
    doc["settings"]["ip_clear"] = [{"ip": "9.9.9.30", "at": int((NOW + timedelta(minutes=1)).timestamp())}]
    with engine.begin() as conn:
        conn.execute(sa.insert(ConfigVersion.__table__).values(
            created_by_label="test", parent_id=vid, apps=doc["apps"], rules=doc["rules"], settings=doc["settings"],
            weakening=True, changes=[]))
        for ip, state in (("9.9.9.10", "confirmed"), ("9.9.9.11", "suspicious"), ("10.20.30.40", "confirmed"),
                          ("1.0.0.5", "confirmed"), ("9.9.8.0/24", "confirmed"), ("9.9.9.30", "confirmed"),
                          ("203.0.113.12", "confirmed"), ("2001:4860::8888", "confirmed")):
            conn.execute(sa.insert(IpReputation.__table__).values(ip=ip, state=state, score=300, first_seen=NOW,
                                                                  last_seen=NOW))
    owner, _, secret = signed_in("owner")
    r = owner.post("/ips/export-cloudflare", {})
    assert r.status_code == 302  # no step-up
    r = owner.post("/ips/export-cloudflare", {"stepup_code": totp_code(secret, 0)})
    assert r.status_code == 200 and r.mimetype == "text/csv"
    ips = sorted(row[0] for row in csv.reader(io.StringIO(r.get_data(as_text=True))))
    assert ips == ["2001:4860::8888", "9.9.9.10"]
    page = owner.get("/ips").get_data(as_text=True)
    assert page.count("exportable") + page.count("do eksportu") >= 2


# ── escaping of attacker-controlled text ─────────────────────────────────────────────────────────
def test_payload_page_is_owner_only_and_inert(app, engine, signed_in):
    with engine.begin() as conn:
        conn.execute(sa.insert(Payload.__table__).values(
            id="5be2d710", rule="WAF-1201", category="xss", target="args:q", app="hub", stage="validated",
            first_seen=NOW, last_seen=NOW, count=2, display="<svg onload=alert(1)>‮gnp.exe"))
        conn.execute(sa.insert(Event.__table__).values(
            stream_id="9-0", ts=NOW, schema=2, client_ip="203.0.113.9", host="x.example", method="GET",
            path="/<script>alert(1)</script>", mode="deceive", action="deceive"))
    op, _, _ = signed_in("operator")
    assert op.get("/payloads").status_code == 403
    owner, _, _ = signed_in("owner")
    html = owner.get("/payloads").get_data(as_text=True)
    assert "&lt;svg onload=alert(1)&gt;" in html and "<svg onload" not in html
    assert "‮" not in html and "\\u202e" in html
    html = owner.get("/events").get_data(as_text=True)
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html


def test_event_apps_and_deception_pages_read_in_plain_language(app, engine, signed_in):
    seed_config(engine)
    with engine.begin() as conn:
        event_id = conn.execute(sa.insert(Event.__table__).values(
            stream_id="11-0", ts=NOW, schema=2, client_ip="198.51.100.7", app="hub", host="x.example", method="POST",
            path="/<b>login</b>", mode="monitor", action="log", recommended="deceive", would="deceive", score=12,
            score_total=15, rule_ids=["WAF-1001"],
            matches=[{"id": "WAF-1001", "category": "sqli", "stage": "validated", "target": "args:<i>q</i>", "score": 12}],
        ).returning(Event.__table__.c.id)).scalar_one()
    viewer, _, _ = signed_in("viewer")
    detail = viewer.get(f"/events/{event_id}")
    assert detail.status_code == 200
    html = detail.get_data(as_text=True)
    # the three questions, the monitor-mode explanation and a human action label instead of the raw code
    assert "Co zrobił WAF?" in html or "What did the WAF do?" in html
    assert "Gdyby ochrona była włączona" in html or "With protection switched on" in html
    assert "Podano wabik" in html or "Decoy served" in html
    assert "&lt;b&gt;login" in html and "<b>login" not in html and "<i>q" not in html
    listing = viewer.get("/events").get_data(as_text=True)
    assert "z włączoną ochroną" in listing or "with protection on" in listing
    for path in ("/apps", "/deception"):  # both list the draft apps with a human mode label
        page = viewer.get(path)
        assert page.status_code == 200, path
        assert "Obserwacja" in page.get_data(as_text=True) or "Monitor" in page.get_data(as_text=True), path
    assert viewer.get("/").status_code == 200  # the overview lists published apps only (none here)


def test_templates_never_mark_safe():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    for path in root.rglob("*.html"):
        text = path.read_text()
        assert "|safe" not in text.replace(" ", "") and "Markup(" not in text, path
        assert "<script" not in text and " style=" not in text, path


# ── audit log and grants ─────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("table", ["audit_events", "config_versions", "published_snapshots"])
def test_append_only_tables(engine, clean, table):
    seed_config(engine, publish=True)
    with engine.begin() as conn:
        conn.execute(sa.insert(AuditEvent.__table__).values(actor_label="t", action="x"))
    for stmt in (f"UPDATE waf.{table} SET created_at = now()" if table != "audit_events" else
                 "UPDATE waf.audit_events SET action = 'y'", f"DELETE FROM waf.{table}", f"TRUNCATE waf.{table} CASCADE"):
        with pytest.raises(sa.exc.DBAPIError, match="append-only"), engine.begin() as conn:
            conn.execute(sa.text(stmt))


def _as(engine, role, stmt):
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(sa.text(f"SET LOCAL ROLE {role}"))
            conn.execute(sa.text(stmt))
            return True
        except sa.exc.ProgrammingError as exc:
            assert "permission denied" in str(exc)
            return False
        finally:
            trans.rollback()


def test_grants(engine, clean):
    seed_config(engine)
    assert _as(engine, "waf_panel", "SELECT count(*) FROM waf.users")
    assert _as(engine, "waf_panel", "INSERT INTO waf.audit_events (actor_label, action) VALUES ('a', 'b')")
    assert not _as(engine, "waf_panel", "DELETE FROM waf.events")
    assert not _as(engine, "waf_panel", "INSERT INTO waf.published_snapshots (serial, config_version_id, reason, key_id, "
                                        "issued_at, expires_at, sha256) VALUES (1, 1, 'x', 'k', now(), now(), 'x')")
    assert not _as(engine, "event_sink", "SELECT count(*) FROM waf.users")
    assert _as(engine, "event_sink", "UPDATE waf.events SET client_ip = '203.0.113.0/24' WHERE false")
    assert not _as(engine, "event_sink", "UPDATE waf.events SET path = 'x' WHERE false")
    assert not _as(engine, "waf_publisher", "SELECT count(*) FROM waf.users")
    assert _as(engine, "waf_publisher", "UPDATE waf.publish_requests SET status = 'failed' WHERE false")
    assert not _as(engine, "waf_publisher", "UPDATE waf.publish_requests SET config_version_id = 1 WHERE false")
    # Live test D2: the publisher's audit insert uses RETURNING id (SQLAlchemy), which needs SELECT on id.
    assert _as(engine, "waf_publisher", "INSERT INTO waf.audit_events (actor_label, action) VALUES ('publisher', 'x') "
                                        "RETURNING id")
    assert not _as(engine, "waf_publisher", "SELECT actor_label FROM waf.audit_events")
    assert not _as(engine, "infra_admin", "SELECT count(*) FROM waf.config_versions")


def test_users_page_create_requires_stepup(app, engine, signed_in):
    owner, _, secret = signed_in("owner")
    form = {"email": "new@example.test", "role": "viewer", "password": "a long enough password"}
    owner.post("/users/new", form)
    from panels.waf_panel.models import User

    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(User.__table__)).scalar() == 1
    owner.post("/users/new", {**form, "stepup_code": totp_code(secret, 0)})
    with engine.connect() as conn:
        row = conn.execute(sa.select(User.__table__).where(User.__table__.c.email == "new@example.test")).one()
        assert row.must_change_password and row.totp_secret_enc is None and row.password_hash.startswith("scrypt:")


# ── planes (ADR-018) ─────────────────────────────────────────────────────────────────────────────
APP_FORM = {"hosts": "shop.example.com", "upstream": "hub_shop", "mode": "deceive", "public_paths": "/d/",
            "deny_paths": "/admin", "never_deceive": "/d/", "deception_profile": "soft-200", **LIMITS}


def test_plane_change_from_the_app_form_needs_owner_and_stepup(app, engine, signed_in):
    seed_config(engine)
    b, _, _ = signed_in("operator")
    b.post("/apps/hub", {**APP_FORM, "plane": "management"})
    assert len(versions(engine)) == 1  # weakening: refused for an operator
    b, _, secret = signed_in("owner")
    b.post("/apps/hub", {**APP_FORM, "plane": "management", "stepup_code": totp_code(secret, 0)})
    rows = versions(engine)
    assert len(rows) == 2 and rows[-1].weakening is True
    hub = rows[-1].apps["apps"][0]
    assert hub["plane"] == "management" and hub["upstream"] == "hub_shop"
    assert [c["path"] for c in rows[-1].changes] == ["apps.hub.plane"]
    # "public" is the default: stored as an absent key, not as "plane": "public"
    b.post("/apps/hub", {**APP_FORM, "plane": "public", "stepup_code": totp_code(secret, 1)})
    rows = versions(engine)
    assert len(rows) == 3 and "plane" not in rows[-1].apps["apps"][0]


def test_app_form_rejects_an_unknown_plane(app, engine, signed_in):
    seed_config(engine)
    b, _, secret = signed_in("owner")
    b.post("/apps/hub", {**APP_FORM, "plane": "admin", "stepup_code": totp_code(secret, 0)})
    assert len(versions(engine)) == 1
