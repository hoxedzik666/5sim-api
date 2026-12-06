"""Every page renders for an admin, with data and empty, in both languages."""
from decimal import Decimal

import pytest

from app.extensions import db


def seed(app):
    from app.jobs.core import create_job
    from app.models import (
        Alert,
        AuditEvent,
        Budget,
        Integration,
        Monitor,
        MonitorCheck,
        NotificationChannel,
        Project,
        Resource,
        Runbook,
        Schedule,
        UsageRecord,
    )

    with app.test_request_context():
        p = Project(name="Billing", slug="billing", description="Payments", tags=["prod"], status="active")
        db.session.add(p)
        db.session.flush()
        r = Resource(project_id=p.id, kind="service", name="billing-api", url="https://example.com", tags=["eu"])
        i = Integration(name="Status API", provider="generic_rest", base_url="https://example.com", health_path="/health",
                        auth_type="none", project_id=p.id, cost_per_call=Decimal("0.01"), last_test_ok=False,
                        last_test_message="timeout")
        bot = Integration(name="Alerts bot", provider="telegram_bot", base_url="https://api.telegram.org",
                          auth_type="telegram_bot", attributes={"bot_username": "hub_bot", "webhook_set": False})
        db.session.add_all([r, i, bot])
        db.session.flush()
        m = Monitor(name="Homepage", kind="http", target="https://example.com", project_id=p.id, last_status="down",
                    consecutive_failures=2)
        db.session.add(m)
        db.session.flush()
        db.session.add_all([
            MonitorCheck(monitor_id=m.id, ok=False, status_code=503, latency_ms=120, message="HTTP 503"),
            Runbook(title="Restart billing", body="1. Check logs\n2. Restart", project_id=p.id, resource_id=r.id),
            Schedule(name="Hourly test", job_type="integration.test", params={"integration_id": i.id}, interval_s=3600),
            NotificationChannel(name="Ops mail", kind="email", target="ops@example.com"),
            UsageRecord(integration_id=i.id, project_id=p.id, metric="api_call", quantity=Decimal(3),
                        unit_cost=Decimal("0.5"), cost=Decimal("1.5"), currency="USD"),
            Budget(name="Monthly", scope="global", limit_amount=Decimal("10"), currency="USD", alert_threshold_pct=10),
            Alert(source_type="monitor", source_id=m.id, severity="critical", title="Homepage is down", status="open"),
            AuditEvent(actor_label="admin@example.com", action="project.created", target_type="project", target_id=str(p.id),
                       details={"fields": ["name"]}),
        ])
        db.session.commit()
        job, _ = create_job("integration.test", {"integration_id": i.id})
        db.session.commit()
        return {"project": p.id, "resource": r.id, "integration": i.id, "bot": bot.id, "monitor": m.id, "job": job.id}


LIST_PAGES = ["/", "/projects/", "/resources/", "/integrations/", "/bots/", "/runbooks/", "/jobs/", "/schedules/",
              "/monitors/", "/alerts/", "/alerts/?status=all", "/channels/", "/costs/", "/usage/", "/budgets/", "/audit/",
              "/admin/users/", "/settings/", "/account", "/account/password", "/admin/users/new"]
NEW_PAGES = ["/projects/new", "/resources/new", "/integrations/new", "/runbooks/new", "/schedules/new",
             "/monitors/new", "/channels/new", "/usage/new", "/budgets/new"]


@pytest.mark.parametrize("lang", ["pl", "en"])
def test_all_pages_render_with_data(app, admin, lang):
    ids = seed(app)
    admin.client.set_cookie("lang", lang)
    pages = LIST_PAGES + NEW_PAGES + [
        f"/projects/{ids['project']}", f"/projects/{ids['project']}/edit",
        f"/resources/{ids['resource']}", f"/resources/{ids['resource']}/edit",
        f"/integrations/{ids['integration']}", f"/integrations/{ids['integration']}/edit",
        f"/integrations/{ids['bot']}", f"/integrations/{ids['integration']}/rotate",
        f"/monitors/{ids['monitor']}", f"/monitors/{ids['monitor']}/edit",
        f"/jobs/{ids['job']}", "/runbooks/1", "/schedules/1", "/schedules/1/edit", "/channels/1", "/usage/1",
        "/budgets/1", "/budgets/1/edit", "/admin/users/1/edit",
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
    resp = admin.get("/theme/light", headers={"Referer": "http://localhost/projects/"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/projects/")
    assert 'data-theme="light"' in admin.get("/").get_data(as_text=True)
    admin.get("/theme/evil")
    assert 'data-theme="light"' in admin.get("/").get_data(as_text=True)
    resp = admin.get("/lang/en", headers={"Referer": "https://evil.example/"})
    assert resp.headers["Location"].endswith("/")
    assert 'lang="en"' in admin.get("/").get_data(as_text=True)


def test_error_pages(app, admin):
    assert admin.get("/projects/999").status_code == 404
    assert admin.get("/no-such-page").status_code == 404
    assert "Operations Hub" in app.test_client().get("/no-such-page").get_data(as_text=True)
