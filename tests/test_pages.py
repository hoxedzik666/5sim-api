"""Every page renders for an admin, with data and empty, in both languages."""
from decimal import Decimal

import pytest

from app.extensions import db


def seed(app):
    from app.jobs.core import create_job
    from app.models import Alert, AuditEvent, Integration, Project, Schedule

    with app.test_request_context():
        p = Project(name="Billing", slug="billing", description="Payments", tags=["prod"], status="active")
        db.session.add(p)
        db.session.flush()
        i = Integration(name="Status API", provider="generic_rest", base_url="https://example.com", health_path="/health",
                        auth_type="none", project_id=p.id, cost_per_call=Decimal("0.01"), last_test_ok=False,
                        last_test_message="timeout")
        bot = Integration(name="Alerts bot", provider="telegram_bot", base_url="https://api.telegram.org",
                          auth_type="telegram_bot", attributes={"bot_username": "hub_bot", "webhook_set": False})
        db.session.add_all([i, bot])
        db.session.flush()
        db.session.add_all([
            Schedule(name="Hourly test", job_type="integration.test", params={"integration_id": i.id}, interval_s=3600),
            Alert(source_type="job", source_id=1, severity="critical", title="Action failed", status="open"),
            AuditEvent(actor_label="admin@example.com", action="integration.created", target_type="integration",
                       target_id=str(i.id), details={"fields": ["name"]}),
        ])
        db.session.commit()
        job, _ = create_job("integration.test", {"integration_id": i.id})
        db.session.commit()
        return {"project": p.id, "integration": i.id, "bot": bot.id, "job": job.id}


LIST_PAGES = ["/", "/integrations/", "/jobs/", "/schedules/", "/audit/", "/admin/users/", "/settings/",
              "/settings/integrations", "/account", "/account/password", "/admin/users/new"]
NEW_PAGES = ["/integrations/new", "/schedules/new"]


@pytest.mark.parametrize("lang", ["pl", "en"])
def test_all_pages_render_with_data(app, admin, lang):
    ids = seed(app)
    admin.client.set_cookie("lang", lang)
    pages = LIST_PAGES + NEW_PAGES + [
        f"/integrations/{ids['integration']}", f"/integrations/{ids['integration']}/edit",
        f"/integrations/{ids['bot']}", f"/integrations/{ids['integration']}/rotate",
        f"/jobs/{ids['job']}", "/schedules/1", "/schedules/1/edit", "/admin/users/1/edit",
    ]
    for path in pages:
        resp = admin.get(path)
        assert resp.status_code == 200, (path, resp.status_code, resp.get_data(as_text=True)[:300])
        html = resp.get_data(as_text=True)
        assert f'lang="{lang}"' in html
        # untranslated keys would show up as dotted identifiers in the page text
        for leftover in ("entity.", "field.", "nav.", "action.", "status."):
            assert f">{leftover}" not in html, (path, leftover)


def test_all_pages_render_empty(app, admin):
    for path in LIST_PAGES + NEW_PAGES:
        resp = admin.get(path)
        assert resp.status_code == 200, (path, resp.status_code)


def test_theme_and_language_cookies(app, admin):
    resp = admin.get("/theme/light", headers={"Referer": "http://localhost/integrations/"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/integrations/")
    assert 'data-theme="light"' in admin.get("/").get_data(as_text=True)
    admin.get("/theme/evil")
    assert 'data-theme="light"' in admin.get("/").get_data(as_text=True)
    resp = admin.get("/lang/en", headers={"Referer": "https://evil.example/"})
    assert resp.headers["Location"].endswith("/")
    assert 'lang="en"' in admin.get("/").get_data(as_text=True)


def test_error_pages(app, admin):
    assert admin.get("/integrations/999").status_code == 404
    assert admin.get("/no-such-page").status_code == 404
    assert "Delivery Hub" in app.test_client().get("/no-such-page").get_data(as_text=True)
