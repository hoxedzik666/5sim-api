"""Apps / onboarding: server-side validation, owner + step-up, status flow, frozen bundle, D1 (the
panel never calls infra-status to create anything)."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
import sqlalchemy as sa
import yaml

from panels.infra_admin import onboarding
from panels.infra_admin.tests.support import audit_rows
from panels.tests.conftest import totp_code

FORM = {"app_id": "blog", "image": "registry.example.org/team/blog:1.4.2", "port": "8080", "health_path": "/healthz",
        "hosts": "blog.example.com, www.blog.example.com", "public_paths": "/\n/static/\n/feed.xml",
        "cpus": "0.5", "memory_mb": "256", "pids": "128", "needs_database": "1"}


def rows(engine):
    with engine.connect() as conn:
        return conn.execute(sa.text("SELECT * FROM infra.onboarding_requests ORDER BY id")).mappings().all()


def advance(app, steps=1):
    app.extensions["test_clock"]["t"] += 30 * steps


# ── validation (pure) ────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(("field", "value"), [
    ("app_id", "Blog"), ("app_id", "b"), ("app_id", "toolongid"), ("app_id", "my-app"), ("app_id", "hub"),
    ("app_id", "web"), ("image", "blog"), ("image", "blog:latest"), ("image", "Blog:1"), ("image", "blog:1 ; rm"),
    ("image", "blog@sha256:abc"), ("port", "80"), ("port", "70000"), ("port", "x"), ("health_path", "healthz"),
    ("health_path", "/../etc"), ("health_path", "/a b"), ("health_path", "//x"), ("hosts", ""),
    ("hosts", "blog.internal"), ("hosts", "blog.example.com:443"), ("hosts", "*.example.com"),
    ("hosts", " ".join(f"h{i}.example.com" for i in range(11))), ("public_paths", ""), ("public_paths", "static/"),
    ("public_paths", "/a/../b"), ("public_paths", "/" + "a" * 256),
    ("public_paths", "\n".join(f"/p{i}" for i in range(101))), ("cpus", "0.05"), ("cpus", "5"), ("cpus", "1.234"),
    ("memory_mb", "32"), ("memory_mb", "9999"), ("pids", "10"), ("pids", "2048"),
])
def test_validation_rejects(field, value):
    spec, errors = onboarding.validate({**FORM, field: value})
    assert spec is None and field in errors, (field, value, errors)


def test_validation_accepts_digest_and_normalises():
    digest = "sha256:" + "a" * 64
    spec, errors = onboarding.validate({**FORM, "image": f"ghcr.io:443/org/blog@{digest}",
                                        "hosts": "Blog.Example.com. blog.example.com", "public_paths": "/ / /api/"})
    assert errors == {} and spec is not None
    assert spec.hosts == ("blog.example.com",) and spec.public_paths == ("/", "/api/")
    assert spec.cpu_milli == 500 and spec.needs_database and not spec.needs_egress


def test_bundle_follows_compose_conventions():
    spec, _ = onboarding.validate({**FORM, "needs_egress": "1"})
    assert spec is not None
    files = onboarding.render_bundle(spec, 2, 7, "owner@example.test", "2026-12-08 10:00 UTC")
    assert set(files) == {"infra/apps/blog.override.yml", "waf/apps/blog.app.json", "infra/gateway/upstreams.blog.conf",
                          "CHECKLIST.md", "MANIFEST.txt"}
    doc = yaml.safe_load(files["infra/apps/blog.override.yml"])
    web = doc["services"]["blog-web"]
    assert web["image"] == FORM["image"] and web["read_only"] is True and web["cap_drop"] == ["ALL"]
    assert web["security_opt"] == ["no-new-privileges:true"] and web["pull_policy"] == "never"
    assert "ports" not in web and all("ports" not in s for s in doc["services"].values())
    assert web["labels"] == {"platform.plane": "application", "platform.app": "blog"}
    assert web["deploy"]["resources"]["limits"] == {"cpus": "0.50", "memory": "256m", "pids": 128}
    assert set(web["networks"]) == {"app-blog-public", "data-blog", "egress-blog", "admin-blog"}
    assert web["healthcheck"]["test"][-1] == "http://127.0.0.1:8080/healthz"
    assert web["depends_on"] == {"blog-db": {"condition": "service_healthy"}}
    dbs = doc["services"]["blog-db"]
    assert dbs["networks"] == ["data-blog"] and dbs["labels"]["platform.plane"] == "data"
    assert dbs["environment"]["POSTGRES_PASSWORD_FILE"] == "/run/secrets/blog_db_password"
    assert doc["services"]["waf-gateway"]["networks"] == {"app-blog-public": {}}
    assert doc["services"]["mgmt-gateway"]["networks"] == {"admin-blog": {}}
    nets = doc["networks"]
    assert nets["app-blog-public"]["internal"] is True and nets["egress-blog"]["internal"] is False
    assert nets["app-blog-public"]["ipam"]["config"][0]["subnet"] == "172.30.24.0/24"
    assert nets["admin-blog"]["ipam"]["config"][0]["subnet"] == "172.30.27.0/24"
    assert all(len(n["driver_opts"]["com.docker.network.bridge.name"]) <= 15 for n in nets.values())
    assert doc["secrets"]["blog_db_password"]["file"] == "./secrets/blog_db_password"
    entry = json.loads(files["waf/apps/blog.app.json"])
    assert entry["mode"] == "monitor" and entry["upstream"] == "blog_web" and entry["fake_passwd"] is False
    assert entry["public_paths"] == ["/", "/static/", "/feed.xml"]
    from panels.waf_panel.configdoc import validate_apps

    assert validate_apps({"schema": 1, "version": "test", "apps": [entry]}) == []
    assert "server blog-web:8080;" in files["infra/gateway/upstreams.blog.conf"]
    checklist = files["CHECKLIST.md"]
    assert "docker-service-onboarding" in checklist and "Owner gates" in checklist and "Verification" in checklist
    assert "empty" in checklist and "every path public" in checklist and "`/static/`" in checklist
    for line in files["MANIFEST.txt"].splitlines():
        digest, path = line.split("  ")
        import hashlib

        assert hashlib.sha256(files[path].encode()).hexdigest() == digest
    # deterministic
    assert onboarding.render_bundle(spec, 2, 7, "owner@example.test", "2026-12-08 10:00 UTC") == files


def test_digest_pinned_image_may_be_pulled_once():
    spec, _ = onboarding.validate({**FORM, "image": "org/blog@sha256:" + "b" * 64, "needs_database": ""})
    assert spec is not None
    doc = yaml.safe_load(onboarding.compose_override(spec, 1, "ref"))
    assert doc["services"]["blog-web"]["pull_policy"] == "missing" and "blog-db" not in doc["services"]
    assert "volumes" not in doc and "secrets" not in doc


# ── flow through the panel ───────────────────────────────────────────────────────────────────────
def test_create_needs_owner_and_stepup(infra_app, engine, infra_signed_in, fake_status):
    b, _, secret = infra_signed_in("owner")
    r = b.post("/apps/new", FORM)
    assert r.status_code == 403 and rows(engine) == []
    r = b.post("/apps/new", {**FORM, "stepup_code": totp_code(secret, 0)})
    assert r.status_code == 302 and r.headers["Location"] == "/apps/1"
    (row,) = rows(engine)
    assert row["status"] == "draft" and row["subnet_slot"] == 2 and row["hosts"] == ["blog.example.com", "www.blog.example.com"]
    assert row["public_paths"] == ["/", "/static/", "/feed.xml"] and row["bundle"] is None
    (ev,) = audit_rows(engine, "infra.onboard")
    assert ev.action == "infra.onboard_created" and ev.after["app_id"] == "blog" and ev.after["status"] == "draft"
    assert fake_status.posts() == []  # D1: nothing is sent to infra-status


def test_invalid_form_is_rerendered_without_consuming_the_code(infra_app, engine, infra_signed_in):
    b, _, secret = infra_signed_in("owner")
    code = totp_code(secret, 0)
    r = b.post("/apps/new", {**FORM, "image": "blog:latest", "public_paths": "", "stepup_code": code})
    assert r.status_code == 422
    html = r.get_data(as_text=True)
    assert "latest" in html and "1-100" in html and 'value="blog"' in html
    assert b.post("/apps/new", {**FORM, "stepup_code": code}).status_code == 302  # code still unused


def test_duplicates_are_refused(infra_app, engine, infra_signed_in):
    b, _, secret = infra_signed_in("owner")
    assert b.post("/apps/new", {**FORM, "stepup_code": totp_code(secret, 0)}).status_code == 302
    r = b.post("/apps/new", {**FORM, "stepup_code": totp_code(secret, 1)})
    assert r.status_code == 422 and "aktywny wniosek z tym id" in r.get_data(as_text=True)
    r = b.post("/apps/new", {**FORM, "app_id": "blog2", "hosts": "blog.example.com", "stepup_code": totp_code(secret, 1)})
    assert r.status_code == 422 and len(rows(engine)) == 1


def test_full_flow_approve_download_apply(infra_app, engine, infra_signed_in, fake_status):
    owner, _, secret = infra_signed_in("owner")
    owner.post("/apps/new", {**FORM, "stepup_code": totp_code(secret, 0)})
    preview = owner.get("/apps/1").get_data(as_text=True)
    assert "Podgląd szkicu" in preview and "blog.override.yml" in preview
    assert owner.get("/apps/1/bundle.zip").status_code == 404  # no download before approval
    assert owner.post("/apps/1/applied", {"confirm": "blog"}).status_code == 302
    assert rows(engine)[0]["status"] == "draft"  # draft cannot jump to applied

    owner.post("/apps/1/approve", {})
    assert rows(engine)[0]["status"] == "draft"  # approval needs a code
    owner.post("/apps/1/approve", {"stepup_code": totp_code(secret, 1)})
    row = rows(engine)[0]
    assert row["status"] == "approved" and row["approved_by_label"] == "owner@example.test"
    assert row["bundle_sha256"] == onboarding.bundle_digest(row["bundle"])

    operator, _, _ = infra_signed_in("operator", email="op@example.test")
    viewer, _, _ = infra_signed_in("viewer", email="v@example.test")
    assert viewer.get("/apps/1/bundle.zip").status_code == 403
    r = operator.get("/apps/1/bundle.zip")
    assert r.status_code == 200 and r.mimetype == "application/zip"
    assert r.headers["Content-Disposition"] == 'attachment; filename="onboarding-blog-1.zip"'
    assert r.headers["X-Bundle-SHA256"] == row["bundle_sha256"]
    with zipfile.ZipFile(io.BytesIO(r.get_data())) as zf:
        names = sorted(zf.namelist())
        assert names == sorted(f"onboarding-blog-1/{p}" for p in row["bundle"])
        assert zf.read("onboarding-blog-1/infra/apps/blog.override.yml").decode() == row["bundle"]["infra/apps/blog.override.yml"]
    assert owner.get("/apps/1/bundle.zip").get_data() == r.get_data()  # deterministic

    assert operator.post("/apps/1/applied", {"confirm": "blog"}).status_code == 403
    owner.post("/apps/1/applied", {"confirm": "wrong"})
    assert rows(engine)[0]["status"] == "approved"
    owner.post("/apps/1/applied", {"confirm": "blog"})
    assert rows(engine)[0]["status"] == "applied"
    actions = [r.action for r in audit_rows(engine, "infra.onboard")]
    assert actions == ["infra.onboard_created", "infra.onboard_approved", "infra.onboard_applied"]
    assert audit_rows(engine, "infra.onboard_approved")[0].after["bundle_sha256"] == row["bundle_sha256"]
    assert owner.post("/apps/1/cancel", {}).status_code == 302 and rows(engine)[0]["status"] == "applied"

    # The applied app's networks are now part of the design: missing -> drift; present -> clean.
    html = owner.get("/networks").get_data(as_text=True)
    assert "app-blog-public" in html and "brak sieci" in html
    nets = fake_status.state["/v1/networks"]
    spec = onboarding.validate(FORM)[0]
    assert spec is not None
    for n in onboarding.app_networks(spec, 2):
        nets.append({"name": f"platform_{n.name}", "internal": n.internal, "subnet": n.subnet, "members": sorted(n.members)})
    html = owner.get("/networks").get_data(as_text=True)
    assert "Zgodne z projektem" in html
    assert fake_status.posts() == []


def test_tampered_bundle_is_not_served(infra_app, engine, infra_signed_in):
    owner, _, secret = infra_signed_in("owner")
    owner.post("/apps/new", {**FORM, "stepup_code": totp_code(secret, 0)})
    owner.post("/apps/1/approve", {"stepup_code": totp_code(secret, 1)})
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE infra.onboarding_requests SET bundle = jsonb_set(bundle, '{CHECKLIST.md}', '\"x\"')"))
    assert owner.get("/apps/1/bundle.zip").status_code == 409


def test_cancel_frees_id_and_slot(infra_app, engine, infra_signed_in):
    owner, _, secret = infra_signed_in("owner")
    owner.post("/apps/new", {**FORM, "stepup_code": totp_code(secret, 0)})
    owner.post("/apps/1/cancel", {})
    assert rows(engine)[0]["status"] == "cancelled"
    assert owner.post("/apps/new", {**FORM, "stepup_code": totp_code(secret, 1)}).status_code == 302
    assert [(r["status"], r["subnet_slot"]) for r in rows(engine)] == [("cancelled", 2), ("draft", 2)]
    assert owner.post("/apps/1/approve", {"stepup_code": totp_code(secret, 1)}).status_code == 302
    assert rows(engine)[0]["status"] == "cancelled"


def test_detail_page_renders_bundle_inert(infra_app, engine, infra_signed_in):
    owner, _, secret = infra_signed_in("owner")
    owner.post("/apps/new", {**FORM, "stepup_code": totp_code(secret, 0)})
    html = owner.get("/apps/1").get_data(as_text=True)
    assert "x-blog-hardening: &amp;blog-hardening" in html and "\\u000a" not in html
    assert "/feed.xml" in html


def test_live_unique_index_protects_against_races(engine, infra_clean):
    insert = ("INSERT INTO infra.onboarding_requests (created_by_label, app_id, image, port, health_path, hosts, public_paths,"
              " needs_egress, needs_database, cpu_milli, memory_mb, pids, subnet_slot, status) VALUES"
              " ('t', :a, 'x:1', 8080, '/h', '[]', '[\"/\"]', false, false, 500, 256, 128, :s, 'draft')")
    with engine.begin() as conn:
        conn.execute(sa.text(insert), {"a": "one", "s": 1})
    for params in ({"a": "one", "s": 2}, {"a": "two", "s": 1}):
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
            conn.execute(sa.text(insert), params)


def test_app_slots_never_overlap_platform_subnets():
    """Every slot handed to an app is outside the subnets of infra/compose.yml and the monitoring overlay."""
    import ipaddress
    from pathlib import Path

    import yaml

    from panels.infra_admin import onboarding

    infra = Path(__file__).resolve().parents[3] / "infra"
    taken = []
    for name in ("compose.yml", "compose.monitoring.yml"):
        doc = yaml.safe_load((infra / name).read_text())
        for net in (doc.get("networks") or {}).values():
            for cfg in ((net or {}).get("ipam") or {}).get("config") or []:
                taken.append(ipaddress.ip_network(cfg["subnet"]))
    assert taken
    for slot in range(onboarding.SLOT_MIN, onboarding.SLOT_MAX + 1):
        if slot in onboarding.RESERVED_SLOTS:
            continue
        base = onboarding.slot_octet(slot)
        for k in range(4):
            net = ipaddress.ip_network(f"172.30.{base + k}.0/24")
            assert not any(net.overlaps(t) for t in taken), (slot, str(net))
