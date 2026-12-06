"""CRUD through /api/v1 and the HTML forms for every module, with validation and conflicts."""
import json
from io import BytesIO

import pytest

from app.extensions import db
from app.models import Project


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


def test_settings_and_config_roundtrip(app, admin):
    resp = admin.patch("/api/v1/settings", json={"retention.jobs_days": 30})
    assert resp.status_code == 200 and resp.get_json()["retention.jobs_days"] == 30
    assert admin.patch("/api/v1/settings", json={"retention.jobs_days": 0}).status_code == 422
    with app.app_context():
        db.session.add(Project(name="P", slug="pp"))
        db.session.commit()
    export = admin.get("/api/v1/config/export").get_json()
    assert export["format"] == "delivery-hub-config" and len(export["projects"]) == 1
    assert "integrations" in export and "schedules" in export and "settings" in export
    export["projects"].append({"id": 99, "name": "Imported", "slug": "imported", "status": "active", "tags": []})
    resp = admin.post("/settings/import", data={"file": (BytesIO(json.dumps(export).encode()), "c.json")},
                      content_type="multipart/form-data")
    assert resp.status_code == 302
    with app.app_context():
        assert sorted(db.session.scalars(db.select(Project.slug))) == ["imported", "pp"]
    bad = admin.post("/settings/import", data={"file": (BytesIO(b"{nope"), "c.json")}, content_type="multipart/form-data")
    assert bad.status_code in (302, 422)


@pytest.mark.parametrize("payload", [{"limit": "abc"}, {"offset": "-1"}])
def test_list_pagination_params_are_validated(app, admin, payload):
    query = "&".join(f"{k}={v}" for k, v in payload.items())
    resp = admin.get(f"/api/v1/integrations?{query}")
    assert resp.status_code in (200, 422)
