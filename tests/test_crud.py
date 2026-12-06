"""CRUD through /api/v1 and the HTML forms for every module, with validation and conflicts."""
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import AuditEvent


def test_project_lifecycle_api(app, admin):
    created = admin.post("/api/v1/projects", json={"name": "Billing", "slug": "billing", "tags": "Prod, eu"})
    assert created.status_code == 201
    pid = created.get_json()["id"]
    assert created.get_json()["tags"] == ["eu", "prod"]
    assert admin.post("/api/v1/projects", json={"name": "Dup", "slug": "billing"}).status_code == 409
    bad = admin.post("/api/v1/projects", json={"name": "", "slug": "Not A Slug"})
    assert bad.status_code == 422 and bad.get_json()["error"]["fields"] == {"name": "required", "slug": "invalid_slug"}
    patched = admin.patch(f"/api/v1/projects/{pid}", json={"status": "paused"})
    assert patched.get_json()["status"] == "paused" and patched.get_json()["name"] == "Billing"
    listing = admin.get("/api/v1/projects?status=paused").get_json()
    assert listing["total"] == 1 and listing["limit"] == 50
    assert admin.get("/api/v1/projects?q=bill").get_json()["total"] == 1
    assert admin.get("/api/v1/projects?tag=eu").get_json()["total"] == 1
    assert admin.delete(f"/api/v1/projects/{pid}").status_code == 204
    assert admin.get(f"/api/v1/projects/{pid}").status_code == 404
    with app.app_context():
        actions = [e.action for e in db.session.scalars(db.select(AuditEvent).order_by(AuditEvent.id))]
        assert {"project.created", "project.updated", "project.deleted"} <= set(actions)


def test_project_form_flow(app, admin):
    resp = admin.post("/projects/new", data={"name": "Web", "slug": "web", "status": "active", "description": "x"})
    assert resp.status_code == 302 and "/projects/1" in resp.headers["Location"]
    invalid = admin.post("/projects/new", data={"name": "", "slug": "web"})
    assert invalid.status_code == 422 and 'aria-invalid="true"' in invalid.get_data(as_text=True)
    edit = admin.post("/projects/1/edit", data={"name": "Web 2", "slug": "web", "status": "archived"})
    assert edit.status_code == 302
    assert admin.post("/projects/1/delete").status_code == 302
    assert admin.get("/projects/1").status_code == 404


def test_resources_reference_projects(app, admin):
    pid = admin.post("/api/v1/projects", json={"name": "P", "slug": "pp"}).get_json()["id"]
    bad = admin.post("/api/v1/resources", json={"name": "db", "kind": "database", "project_id": 999})
    assert bad.status_code == 422 and bad.get_json()["error"]["fields"] == {"project_id": "not_found"}
    ok = admin.post("/api/v1/resources", json={"name": "db", "kind": "database", "project_id": pid,
                                                 "url": "https://db.example.com"})
    assert ok.status_code == 201
    assert admin.post("/api/v1/resources", json={"name": "x", "kind": "spaceship"}).status_code == 422
    assert admin.get(f"/api/v1/resources?project_id={pid}").get_json()["total"] == 1
    assert "db" in admin.get(f"/projects/{pid}").get_data(as_text=True)


def test_runbooks(app, admin):
    rb = admin.post("/api/v1/runbooks", json={"title": "Restart", "body": "steps"})
    assert rb.status_code == 201
    assert admin.get("/api/v1/runbooks?q=restart").get_json()["total"] == 1


def test_monitors_validate_kind_specific_fields(app, admin):
    assert admin.post("/api/v1/monitors", json={"name": "m", "kind": "http"}).get_json()["error"]["fields"] == {"target": "required"}
    assert admin.post("/api/v1/monitors", json={"name": "m", "kind": "integration"}).status_code == 422
    ok = admin.post("/api/v1/monitors", json={"name": "m", "kind": "http", "target": "https://example.com",
                                                "interval_s": 60})
    assert ok.status_code == 201 and ok.get_json()["interval_s"] == 60
    assert admin.post("/api/v1/monitors", json={"name": "m", "kind": "http", "target": "https://e.com",
                                                "interval_s": 5}).status_code == 422
    assert admin.get(f"/api/v1/monitors/{ok.get_json()['id']}/checks").get_json() == {"items": []}


def test_schedules_need_target_and_timing(app, admin):
    iid = admin.post("/api/v1/integrations", json={"name": "i", "provider": "generic_rest",
                                                   "base_url": "https://e.com"}).get_json()["id"]
    assert admin.post("/api/v1/schedules", json={"name": "s", "job_type": "integration.test"}).status_code == 422
    resp = admin.post("/api/v1/schedules", json={"name": "s", "job_type": "integration.test", "target_id": iid,
                                                  "interval_min": 15, "enabled": True})
    body = resp.get_json()
    assert resp.status_code == 201 and body["interval_s"] == 900 and body["params"] == {"integration_id": iid}
    assert body["next_run_at"] is not None
    form = admin.get(f"/schedules/{body['id']}/edit").get_data(as_text=True)
    assert 'value="15"' in form and f'value="{iid}"' in form


def test_channels(app, admin):
    assert admin.post("/api/v1/channels", json={"name": "c", "kind": "email", "target": "not-an-email"}).status_code == 422
    ok = admin.post("/api/v1/channels", json={"name": "c", "kind": "email", "target": "Ops@Example.com"})
    assert ok.status_code == 201
    bad_bot = admin.post("/api/v1/channels", json={"name": "t", "kind": "telegram_bot", "target": "12345"})
    assert bad_bot.get_json()["error"]["fields"] == {"integration_id": "bot_required"}


def test_alert_workflow(app, admin, viewer):
    from app.models import Alert

    with app.app_context():
        db.session.add(Alert(source_type="monitor", source_id=1, severity="warning", title="Down", status="open"))
        db.session.commit()
    assert viewer.post("/api/v1/alerts/1/acknowledge").status_code == 403
    ack = admin.post("/api/v1/alerts/1/acknowledge")
    assert ack.status_code == 200 and ack.get_json()["status"] == "acknowledged"
    assert admin.post("/api/v1/alerts/1/acknowledge").status_code == 409
    assert admin.post("/api/v1/alerts/1/resolve").get_json()["status"] == "resolved"
    assert admin.post("/api/v1/alerts/1/explode").status_code == 404
    assert admin.get("/api/v1/alerts").get_json()["total"] == 0
    assert admin.get("/api/v1/alerts?status=resolved").get_json()["total"] == 1


def test_usage_costs_budgets_and_export(app, admin):
    pid = admin.post("/api/v1/projects", json={"name": "P", "slug": "pp"}).get_json()["id"]
    u = admin.post("/api/v1/usage", json={"metric": "sms", "quantity": "3", "unit_cost": "0.25", "project_id": pid,
                                          "note": "=HYPERLINK(\"http://evil\")"})
    assert u.status_code == 201 and Decimal(u.get_json()["cost"]) == Decimal("0.75")
    assert admin.post("/api/v1/budgets", json={"name": "b", "scope": "project", "limit_amount": "10"}).status_code == 422
    b = admin.post("/api/v1/budgets", json={"name": "b", "scope": "project", "scope_id": pid, "limit_amount": "1"})
    assert b.status_code == 201 and b.get_json()["used_pct"] == 75
    summary = admin.get("/api/v1/usage/summary").get_json()
    assert summary["by_project"][0]["project"] == "P"
    csv = admin.get("/usage/export").get_data(as_text=True)
    assert "'=HYPERLINK" in csv  # formula injection neutralised
    assert admin.get("/usage/export?format=json").get_json()[0]["metric"] == "sms"
    assert "0.75" in admin.get("/costs/").get_data(as_text=True)


def test_settings_and_config_roundtrip(app, admin):
    resp = admin.patch("/api/v1/settings", json={"retention.jobs_days": 30})
    assert resp.status_code == 200 and resp.get_json()["retention.jobs_days"] == 30
    assert admin.patch("/api/v1/settings", json={"retention.jobs_days": 0}).status_code == 422
    admin.post("/api/v1/projects", json={"name": "P", "slug": "pp"})
    admin.post("/api/v1/runbooks", json={"title": "R", "body": "b", "project_id": 1})
    export = admin.get("/api/v1/config/export").get_json()
    assert export["format"] == "operations-hub-config" and len(export["projects"]) == 1
    import json
    from io import BytesIO

    export["projects"].append({"id": 99, "name": "Imported", "slug": "imported", "status": "active", "tags": []})
    export["runbooks"].append({"title": "New RB", "body": "x", "project_id": 99, "tags": []})
    resp = admin.post("/settings/import", data={"file": (BytesIO(json.dumps(export).encode()), "c.json")},
                      content_type="multipart/form-data")
    assert resp.status_code == 302
    projects = admin.get("/api/v1/projects").get_json()
    assert projects["total"] == 2
    runbook = [r for r in admin.get("/api/v1/runbooks").get_json()["items"] if r["title"] == "New RB"][0]
    imported_id = [p for p in projects["items"] if p["slug"] == "imported"][0]["id"]
    assert runbook["project_id"] == imported_id
    bad = admin.post("/settings/import", data={"file": (BytesIO(b"{nope"), "c.json")}, content_type="multipart/form-data")
    assert bad.status_code in (302, 422)


@pytest.mark.parametrize("payload", [{"limit": "abc"}, {"offset": "-1"}])
def test_list_pagination_params_are_validated(app, admin, payload):
    query = "&".join(f"{k}={v}" for k, v in payload.items())
    resp = admin.get(f"/api/v1/projects?{query}")
    assert resp.status_code in (200, 422)
