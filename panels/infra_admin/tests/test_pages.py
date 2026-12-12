"""Infra admin pages: RBAC, every route guarded, infra-status down/invalid, host data, escaping, CSP,
no token in pages or logs, i18n coverage."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pytest
import sqlalchemy as sa

from panels.infra_admin.tests.support import NOW, TOKEN
from panels.tests.conftest import Browser

ROOT = Path(__file__).resolve().parents[2]  # panels/
RANK = {"viewer": 1, "operator": 2, "owner": 3}
PAGES = {
    "/": "viewer", "/resources": "viewer", "/networks": "viewer", "/wireguard": "viewer", "/backups": "viewer",
    "/certificates": "viewer", "/apps": "viewer", "/apps/1": "viewer", "/account": "viewer", "/stepup": "viewer",
    "/apps/1/bundle.zip": "operator", "/audit": "operator", "/users": "owner",
}
DATA_PAGES = ("/", "/resources", "/networks", "/wireguard", "/backups", "/certificates")


def seed_request(engine, status="approved"):
    from panels.infra_admin import onboarding

    spec = onboarding.Spec(app_id="blog", image="registry.example.org/blog:1.4.2", port=8080, health_path="/healthz",
                           hosts=("blog.example.com",), public_paths=("/", "/static/"), needs_egress=False,
                           needs_database=True, cpu_milli=500, memory_mb=256, pids=128)
    files = onboarding.render_bundle(spec, 1, 1, "seed@example.test", "2026-12-08 00:00 UTC")
    with engine.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO infra.onboarding_requests (created_by_label, app_id, image, port, health_path, hosts, public_paths,"
            " needs_egress, needs_database, cpu_milli, memory_mb, pids, subnet_slot, status, bundle, bundle_sha256)"
            " VALUES ('seed', 'blog', :image, 8080, '/healthz', CAST(:hosts AS jsonb), CAST(:paths AS jsonb), false, true,"
            " 500, 256, 128, 1, :status, CAST(:bundle AS jsonb), :sha)"),
            {"image": spec.image, "hosts": json.dumps(list(spec.hosts)), "paths": json.dumps(list(spec.public_paths)),
             "status": status, "bundle": json.dumps(files) if status != "draft" else None,
             "sha": onboarding.bundle_digest(files) if status != "draft" else None})
    return spec


# ── RBAC ─────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("role", ["viewer", "operator", "owner"])
def test_rbac_per_page(infra_app, engine, infra_signed_in, role):
    seed_request(engine)
    b, _, _ = infra_signed_in(role)
    for url, need in PAGES.items():
        code = b.get(url).status_code
        if RANK[role] >= RANK[need]:
            assert code == 200, (role, url, code)
        else:
            assert code == 403, (role, url, code)


def test_anonymous_is_redirected_everywhere(infra_app, infra_user):
    infra_user()  # initialise the panel so requests are not sent to the first-run wizard (/setup)
    b = Browser(infra_app)
    for url in PAGES:
        r = b.get(url)
        assert r.status_code == 302 and r.headers["Location"].startswith("/login"), url


def test_every_route_has_a_role_guard(infra_app):
    public = {"static", "healthz", "auth.login", "auth.totp", "auth.logout", "auth.set_lang",
              "setup.welcome", "setup.admin"}
    seen = set()
    for rule in infra_app.url_map.iter_rules():
        seen.add(rule.endpoint)
        if rule.endpoint in public:
            continue
        view = infra_app.view_functions[rule.endpoint]
        assert getattr(view, "required_role", None) in RANK, rule.endpoint
    owner_only = {"infra.restart", "infra.apps_create", "infra.apps_approve", "infra.apps_applied", "infra.apps_cancel"}
    for endpoint in owner_only:
        assert infra_app.view_functions[endpoint].required_role == "owner", endpoint
    assert {"infra.services", "infra.resources", "infra.networks", "infra.wireguard", "infra.backups",
            "infra.certificates", "infra.apps", "admin.users", "admin.audit_log"} <= seen


@pytest.mark.parametrize("url", ["/services/web/restart", "/apps/new", "/apps/1/approve", "/apps/1/applied",
                                 "/apps/1/cancel"])
def test_mutations_are_owner_only(infra_app, engine, infra_signed_in, fake_status, url):
    seed_request(engine, status="draft")
    for role in ("viewer", "operator"):
        b, _, _ = infra_signed_in(role)
        assert b.post(url, {"confirm": "web", "stepup_code": "123456"}).status_code == 403, (role, url)
    assert fake_status.posts() == []


def test_healthz_and_client_cert_gate(infra_app, infra_user):
    infra_user()  # initialise the panel so /login serves the form instead of the first-run wizard
    c = infra_app.test_client()
    assert c.get("/healthz").get_json() == {"status": "ok"}
    assert c.get("/login").status_code == 403
    assert c.get("/login", headers={"X-Client-Verify": "SUCCESS"}).status_code == 200


# ── pages with data ──────────────────────────────────────────────────────────────────────────────
def test_services_grouped_by_plane_with_restart_for_owner_only(infra_app, infra_signed_in):
    owner, _, _ = infra_signed_in("owner")
    html = owner.get("/").get_data(as_text=True)
    for plane in ("Publiczna", "Aplikacje", "Dane", "Sterowanie WAF", "Zarządzanie"):
        assert plane in html
    assert html.count('class="panel plane-group"') == 5
    assert 'health is-unhealthy">running · unhealthy' in html and 'health is-starting">running · starting' in html
    assert 'health is-stopped">exited' in html
    assert "/services/web/restart" in html and "/services/scheduler/restart" in html
    assert "/services/db/restart" not in html and "/services/infra-status/restart" not in html
    assert "2026.12.1" in html and "d " in html  # image tag and uptime
    viewer, _, _ = infra_signed_in("viewer", email="v@example.test")
    assert "/restart" not in viewer.get("/").get_data(as_text=True)


def test_resources_meters_are_class_steps(infra_app, infra_signed_in):
    b, _, _ = infra_signed_in("viewer")
    html = b.get("/resources").get_data(as_text=True)
    assert "meter-fill is-ok v-40" in html  # web 200/512 MiB = 39 %
    assert "meter-fill is-crit v-100" in html  # shop pids 250/256, memory 97.7 %
    assert "200.0 MiB / 512.0 MiB" in html and "250 / 256" in html
    assert "bez limitu" in html  # db has no memory limit
    assert " style=" not in html


def test_networks_page_without_drift(infra_app, infra_signed_in):
    b, _, _ = infra_signed_in("viewer")
    html = b.get("/networks").get_data(as_text=True)
    assert "Zgodne z projektem" in html and "is-drift" not in html
    assert "migrate" in html and "panels-migrate" in html  # one-shot note


def test_networks_page_shows_drift(infra_app, infra_signed_in, fake_status):
    nets = fake_status.state["/v1/networks"]
    for n in nets:
        if n["name"] == "platform_mgmt":
            n["members"].append("shop")
        if n["name"] == "platform_status":
            n["internal"] = False
    fake_status.state["/v1/networks"] = [n for n in nets if n["name"] != "platform_socket"]
    b, _, _ = infra_signed_in("viewer")
    html = b.get("/networks").get_data(as_text=True)
    assert "3 sieci z odchyleniem" in html
    assert "brak sieci" in html and 'chip chip-danger">shop' in html and "Flaga internal" in html


def test_host_pages(infra_app, infra_signed_in):
    b, _, _ = infra_signed_in("viewer")
    wg = b.get("/wireguard").get_data(as_text=True)
    assert "owner-laptop" in wg and "AAAAbbbb…" in wg and "nigdy" in wg and "10.0 MiB" in wg
    assert "IIIIjjjj" not in wg  # only a key hint
    assert "runbook" in wg.lower()
    backups = b.get("/backups").get_data(as_text=True)
    assert "hub_20261207.dump" in backups and "hub_20261206.dump" not in backups  # latest per database
    assert "starsza niż 26 h" in backups  # waf backup is 30 h old
    assert "Kopie poza serwerem (restic)" in backups and "cf877dec0123" in backups and "trwała 12.4 s" in backups
    certs = b.get("/certificates").get_data(as_text=True)
    assert re.search(r'badge badge-warning">(9|10) dni', certs)
    assert "mgmt-client-crl" in certs and "badge-success" in certs


def test_host_json_missing_shows_no_data(infra_app, infra_signed_in, fake_status):
    fake_status.state["/v1/host"] = {"wireguard": None, "backups": None, "certs": None}
    b, _, _ = infra_signed_in("viewer")
    for url in ("/wireguard", "/backups", "/certificates"):
        r = b.get(url)
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "Brak danych (plik statusu" in html and "status-banner" not in html, url


def test_stale_host_file_is_flagged(infra_app, infra_signed_in, fake_status):
    fake_status.state["/v1/host"]["certs"]["generated_at"] = NOW - 3600
    b, _, _ = infra_signed_in("viewer")
    assert "starszy niż 10 minut" in b.get("/certificates").get_data(as_text=True)


# ── infra-status failures ────────────────────────────────────────────────────────────────────────
def test_infra_status_down_shows_banner_not_500(infra_app, infra_signed_in, fake_status):
    b, _, _ = infra_signed_in("viewer")
    fake_status.stop()
    for url in DATA_PAGES:
        r = b.get(url)
        assert r.status_code == 200, url
        html = r.get_data(as_text=True)
        assert "status-banner" in html and "unreachable" in html, url


@pytest.mark.parametrize(("override", "code"), [
    ((502, {"error": "docker_unavailable"}), "http_502"),
    ((200, {"not": "a list"}), "invalid_response"),
    ((200, b"<html>oops</html>"), "invalid_response"),
    ((302, {}), "redirect"),
])
def test_infra_status_errors_show_banner(infra_app, infra_signed_in, fake_status, override, code):
    for path in ("/v1/containers", "/v1/stats", "/v1/networks"):
        fake_status.overrides[path] = override
    b, _, _ = infra_signed_in("viewer")
    for url in ("/", "/resources", "/networks"):
        r = b.get(url)
        assert r.status_code == 200
        assert code in r.get_data(as_text=True), (url, code)


def test_wrong_token_is_reported_as_unauthorized(infra_app, infra_signed_in, fake_status):
    fake_status.token = "a-different-token-value-0000000000"
    b, _, _ = infra_signed_in("viewer")
    assert "unauthorized" in b.get("/").get_data(as_text=True)


def test_requests_carry_bearer_and_no_redirect_follow(infra_app, infra_signed_in, fake_status):
    b, _, _ = infra_signed_in("viewer")
    b.get("/networks")
    gets = [r for r in fake_status.requests if r["method"] == "GET"]
    assert gets and all(r["headers"].get("Authorization") == f"Bearer {TOKEN}" for r in gets)
    assert {r["path"] for r in gets} <= {"/v1/containers", "/v1/networks"}


# ── secrets, escaping, CSP ───────────────────────────────────────────────────────────────────────
def test_no_token_in_pages_or_logs(infra_app, engine, infra_signed_in, fake_status, caplog):
    from panels.tests.conftest import totp_code

    caplog.set_level(logging.DEBUG)
    seed_request(engine)
    b, _, secret = infra_signed_in("owner")
    bodies = [b.get(url).get_data(as_text=True) for url in [*DATA_PAGES, "/apps", "/apps/1", "/audit", "/users"]]
    b.post("/services/web/restart", {"confirm": "web", "stepup_code": totp_code(secret, 0)})
    fake_status.stop()
    bodies += [b.get(url).get_data(as_text=True) for url in DATA_PAGES]
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(b.get("/apps/1/bundle.zip").get_data())) as zf:
        bodies += [zf.read(n).decode() for n in zf.namelist()]
    blob = "\n".join(bodies)
    assert TOKEN not in blob and "SECRETVALUE" not in blob
    assert TOKEN not in caplog.text and "SECRETVALUE" not in caplog.text
    with engine.connect() as conn:
        dump = json.dumps([list(map(str, r)) for r in conn.execute(sa.text("SELECT * FROM infra.audit_events"))])
    assert TOKEN not in dump
    from panels.infra_admin.views import client

    with infra_app.app_context():
        assert TOKEN not in repr(client()) and TOKEN not in repr(infra_app.extensions["panel_config"])


def test_hostile_values_are_inert(infra_app, infra_signed_in, fake_status):
    fake_status.state["/v1/containers"][0].update(service="<script>alert(1)</script>", app="x‮y",
                                                  image="evil:<img src=x onerror=alert(1)>")
    fake_status.state["/v1/host"]["wireguard"]["peers"][0]["name"] = "<b>peer</b>"
    b, _, _ = infra_signed_in("owner")
    html = b.get("/").get_data(as_text=True)
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html
    assert "‮" not in html and "\\u202e" in html
    assert "<img src=x" not in html
    wg = b.get("/wireguard").get_data(as_text=True)
    assert "<b>peer</b>" not in wg and "&lt;b&gt;peer" in wg


def test_csp_header_and_templates_without_inline_code(infra_app, infra_signed_in):
    b, _, _ = infra_signed_in("owner")
    for url in [*DATA_PAGES, "/apps"]:
        r = b.get(url)
        csp = r.headers["Content-Security-Policy"]
        assert "script-src 'self'" in csp and "style-src 'self'" in csp and "frame-ancestors 'none'" in csp
        html = r.get_data(as_text=True)
        assert "<script" not in html and " style=" not in html and "onclick" not in html.lower(), url
    for path in (ROOT / "infra_admin" / "templates").rglob("*.html"):
        text = path.read_text()
        assert "|safe" not in text.replace(" ", "") and "Markup(" not in text, path
        assert "<script" not in text and " style=" not in text and "<style" not in text, path


def test_meter_classes_exist_in_css():
    css = (ROOT / "static" / "css" / "panel.css").read_text()
    for cls in [".v-0", ".v-10", ".v-100", ".meter-fill.is-warn", ".meter-fill.is-crit", ".health.is-unhealthy",
                ".plane-group", ".services", ".chip-danger"]:
        assert cls in css, cls


def test_catalogues_cover_infra_admin():
    pl = json.loads((ROOT / "i18n" / "pl.json").read_text())
    en = json.loads((ROOT / "i18n" / "en.json").read_text())
    assert set(pl) == set(en)
    used: set[str] = set()
    pkg = ROOT / "infra_admin"
    for path in pkg.rglob("*.html"):
        used |= set(re.findall(r"""\bt\(\s*["']([a-z0-9_.-]+)["']""", path.read_text()))
        for pair in re.findall(r"""field\("[a-z_]+", "([a-z0-9_.]+)", "([a-z0-9_.]+)\"""", path.read_text()):
            used |= set(pair)
    for path in pkg.glob("*.py"):
        text = path.read_text()
        used |= set(re.findall(r"""flash\(\s*["']([a-z0-9_.]+)["']""", text))
        used |= set(re.findall(r'"((?:onboard|infra)\.[a-z0-9_]+\.[a-z0-9_.]+)"', text))
    from panels.infra_admin.design import PLANES
    from panels.infra_admin.views import RESTART_ERRORS

    dynamic = {f"infra.plane.{p}" for p in (*PLANES, "other")}
    dynamic |= {f"infra.restart.error.{c}" for c in (*RESTART_ERRORS, "other")}
    dynamic |= {f"onboard.status.{s}" for s in ("draft", "approved", "applied", "cancelled")}
    missing = sorted(k for k in used | dynamic if k not in en and not k.endswith("."))
    assert missing == []
