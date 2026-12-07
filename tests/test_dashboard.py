"""Overview page data (goal 6): KPIs, 14-day trend, deliveries in progress and the stored 5SIM balance.

Page assertions check status codes only: the overview template is being redesigned separately.
"""
from __future__ import annotations

import secrets
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from app.extensions import db
from app.models import DeliveryLink, Integration, Job
from app.modules import dashboard
from app.services import delivery
from tests.test_delivery import make_product

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)


def add_link(product_id: int, *, created: datetime, status: str = "active", delivered: datetime | None = None,
             claimed: datetime | None = None) -> int:
    link = DeliveryLink(product_id=product_id, token_hash=secrets.token_hex(32), status=status,
                        expires_at=created + timedelta(days=30), created_at=created, delivered_at=delivered,
                        claimed_at=claimed)
    db.session.add(link)
    db.session.flush()
    return link.id


def add_failed_action(queued: datetime) -> None:
    db.session.add(Job(type="delivery.action", status="failed", queued_at=queued))
    db.session.flush()


def add_fivesim(*, status: str = "active", message: str = "", ok: bool | None = None,
                tested: datetime | None = None) -> Integration:
    integration = Integration(name=f"5SIM {secrets.token_hex(2)}", provider="fivesim", status=status,
                              last_test_message=message, last_test_ok=ok, last_tested_at=tested)
    db.session.add(integration)
    db.session.flush()
    return integration


# ── KPIs ─────────────────────────────────────────────────────────────────────
def test_kpis_empty_have_no_claim_rate(app):
    with app.app_context():
        kpis = dashboard.delivery_kpis(NOW)
    assert kpis == {"created": 0, "delivered": 0, "claim_rate": None, "failed_actions": 0,
                    "prev": {"created": 0, "delivered": 0, "claim_rate": None, "failed_actions": 0}}


def test_kpi_windows_split_current_and_previous_week(app):
    pid = make_product(app)
    with app.app_context():
        add_link(pid, created=NOW - timedelta(days=1), status="delivered", delivered=NOW - timedelta(hours=20))
        add_link(pid, created=NOW - timedelta(days=2))
        add_link(pid, created=NOW - timedelta(days=3))
        add_link(pid, created=NOW - timedelta(days=4))
        # Created 8 days ago, delivered 6 days ago: created counts in `prev`, delivered in the current week.
        add_link(pid, created=NOW - timedelta(days=8), status="delivered", delivered=NOW - timedelta(days=6))
        add_link(pid, created=NOW - timedelta(days=13), status="delivered", delivered=NOW - timedelta(days=12))
        add_link(pid, created=NOW - timedelta(days=20))  # outside both windows
        add_failed_action(NOW - timedelta(days=2))
        add_failed_action(NOW - timedelta(days=9))
        add_failed_action(NOW - timedelta(days=30))
        db.session.add(Job(type="delivery.action", status="succeeded", queued_at=NOW - timedelta(days=1)))
        db.session.add(Job(type="integration.test", status="failed", queued_at=NOW - timedelta(days=1)))
        db.session.commit()
        kpis = dashboard.delivery_kpis(NOW)
    assert (kpis["created"], kpis["delivered"], kpis["failed_actions"]) == (4, 2, 1)
    assert kpis["claim_rate"] == pytest.approx(0.5)
    prev = kpis["prev"]
    assert (prev["created"], prev["delivered"], prev["failed_actions"]) == (2, 1, 1)
    assert prev["claim_rate"] == pytest.approx(0.5)


# ── Trend ────────────────────────────────────────────────────────────────────
def test_trend_has_14_zero_filled_days_bucketed_in_utc(app):
    pid = make_product(app)
    midnight = datetime(2026, 3, 10, tzinfo=timezone.utc)
    with app.app_context():
        add_link(pid, created=midnight - timedelta(seconds=1))  # 9 March, 23:59:59 UTC
        add_link(pid, created=midnight, status="delivered", delivered=midnight + timedelta(hours=1))
        # 00:30 on 10 March in Warsaw (UTC+1) is still 9 March in UTC.
        add_link(pid, created=datetime(2026, 3, 10, 0, 30, tzinfo=timezone(timedelta(hours=1))))
        add_link(pid, created=datetime(2026, 2, 25, 12, tzinfo=timezone.utc))  # first day of the window
        add_link(pid, created=datetime(2026, 2, 24, 23, 59, tzinfo=timezone.utc))  # one day too old
        db.session.commit()
        db.session.execute(db.text("SET TIME ZONE 'Europe/Warsaw'"))  # bucketing must not depend on it
        trend = dashboard.delivery_trend(NOW)
        db.session.rollback()
    assert len(trend) == 14
    assert trend[0]["day"] == date(2026, 2, 25) and trend[-1]["day"] == date(2026, 3, 10)
    assert all(isinstance(d["day"], date) for d in trend)
    assert [d["day"] for d in trend] == sorted(d["day"] for d in trend)
    by_day = {d["day"]: (d["created"], d["delivered"]) for d in trend}
    assert by_day[date(2026, 3, 9)] == (2, 0)
    assert by_day[date(2026, 3, 10)] == (1, 1)
    assert by_day[date(2026, 2, 25)] == (1, 0)
    assert sum(d["created"] for d in trend) == 4
    assert by_day[date(2026, 3, 1)] == (0, 0)


def _dashboard_statements(app, pid: int, links: int) -> tuple[list[str], dict]:
    with app.app_context():
        for i in range(links):
            add_link(pid, created=NOW - timedelta(days=i), status="delivered", delivered=NOW - timedelta(days=i))
        db.session.commit()
        statements: list[str] = []
        listener = lambda *args: statements.append(args[2])  # noqa: E731
        event.listen(db.engine, "before_cursor_execute", listener)
        try:
            data = dashboard.dashboard_data(NOW)
        finally:
            event.remove(db.engine, "before_cursor_execute", listener)
    return statements, data


def test_trend_uses_fixed_number_of_queries(app):
    """The query count does not grow with the data (no N+1): one link and eleven more cost the same."""
    pid = make_product(app)
    few, _ = _dashboard_statements(app, pid, 1)
    many, data = _dashboard_statements(app, pid, 10)
    assert len(many) == len(few), many
    # trend, KPIs, in-progress, 5SIM status and the five platform aggregates of `platform_stats`
    assert len(many) <= 11, many
    assert data["trend_max"] == 2


# ── In progress ──────────────────────────────────────────────────────────────
def test_in_progress_oldest_first_with_stuck_flag_and_cap(app):
    pid = make_product(app)
    timeout = 10
    with app.app_context():
        assert delivery.handoff_timeout_min() == timeout
        stuck_id = add_link(pid, created=NOW - timedelta(hours=2), status="handoff",
                            claimed=NOW - timedelta(minutes=timeout + 5))
        fresh_id = add_link(pid, created=NOW - timedelta(hours=1), status="claimed", claimed=NOW - timedelta(minutes=2))
        for i in range(8):
            add_link(pid, created=NOW - timedelta(hours=1), status="claimed", claimed=NOW - timedelta(seconds=i))
        add_link(pid, created=NOW, status="delivered", claimed=NOW - timedelta(hours=5), delivered=NOW)
        add_link(pid, created=NOW, status="active")
        db.session.commit()
        data = dashboard.in_progress_links(NOW)
        rows = data["in_progress"]
        assert data["in_progress_count"] == 10
        assert len(rows) == 8
        assert [r["link"].id for r in rows[:2]] == [stuck_id, fresh_id]
        assert rows[0] == {"link": rows[0]["link"], "stuck": True, "minutes": timeout + 5}
        assert (rows[1]["stuck"], rows[1]["minutes"]) == (False, 2)
        claimed = [r["link"].claimed_at for r in rows]
        assert claimed == sorted(claimed)
        assert rows[0]["link"].product.id == pid  # eager-loaded with the link


def test_in_progress_stuck_follows_timeout_setting(app, monkeypatch):
    pid = make_product(app)
    monkeypatch.setattr(delivery, "handoff_timeout_min", lambda: 3)
    with app.app_context():
        add_link(pid, created=NOW, status="claimed", claimed=NOW - timedelta(minutes=4))
        add_link(pid, created=NOW, status="claimed", claimed=None)
        db.session.commit()
        rows = dashboard.in_progress_links(NOW)["in_progress"]
    assert [(r["stuck"], r["minutes"]) for r in rows] == [(True, 4), (False, 0)]


def test_in_progress_empty(app):
    with app.app_context():
        assert dashboard.in_progress_links(NOW) == {"in_progress": [], "in_progress_count": 0}


# ── 5SIM balance ─────────────────────────────────────────────────────────────
def test_fivesim_none_without_active_integration(app):
    with app.app_context():
        assert dashboard.fivesim_status() is None
        add_fivesim(status="disabled", message="balance 5")
        db.session.commit()
        assert dashboard.fivesim_status() is None


def test_fivesim_balance_from_last_test(app):
    with app.app_context():
        first = add_fivesim(message="balance 12.34", ok=True, tested=NOW)
        add_fivesim(message="balance 99")  # a later integration is not the one in use
        db.session.commit()
        status = dashboard.fivesim_status()
        assert status is not None
        assert status["integration"].id == first.id
        assert (status["balance"], status["ok"], status["checked_at"]) == ("12.34", True, NOW)


@pytest.mark.parametrize("message", ["", "http_401", "balance None", "balance 12.34; DROP", "balance <b>1</b>",
                                     "timeout balance 3", "balance  1"])
def test_fivesim_balance_rejects_other_messages(app, message):
    with app.app_context():
        add_fivesim(message=message, ok=False, tested=NOW)
        db.session.commit()
        status = dashboard.fivesim_status()
        assert status is not None and status["balance"] is None and status["ok"] is False


def test_fivesim_status_makes_no_outbound_call(app, monkeypatch):
    from app.services import outbound

    def boom(*args, **kwargs):
        raise AssertionError("no outbound HTTP during the overview request")

    monkeypatch.setattr(outbound, "test_integration", boom)
    monkeypatch.setattr(outbound, "json_check", boom)
    with app.app_context():
        add_fivesim(message="balance 0", ok=True, tested=NOW)
        db.session.commit()
        assert dashboard.fivesim_status()["balance"] == "0"


# ── Page and API ─────────────────────────────────────────────────────────────
def _seed(app) -> None:
    pid = make_product(app)
    with app.app_context():
        now = datetime.now(timezone.utc)
        add_link(pid, created=now - timedelta(hours=3), status="delivered", delivered=now - timedelta(hours=2))
        add_link(pid, created=now - timedelta(hours=1), status="handoff", claimed=now - timedelta(minutes=30))
        add_failed_action(now - timedelta(hours=1))
        add_fivesim(message="balance 3.5", ok=True, tested=now)
        db.session.commit()


@pytest.mark.parametrize("who", ["viewer", "admin"])
def test_overview_page_renders(app, request, rendered, who):
    _seed(app)
    session = request.getfixturevalue(who)
    resp = session.get("/")
    assert resp.status_code == 200
    assert "dashboard/overview.html" in rendered


def test_overview_page_requires_login(app):
    resp = app.test_client().get("/")
    assert resp.status_code in (302, 401)


def test_overview_api_keeps_old_keys_and_adds_kpis_and_trend(app, viewer):
    _seed(app)
    body = viewer.get("/api/v1/overview").get_json()
    assert {"counts", "jobs_24h", "alerts", "kpis", "trend"} <= set(body)
    assert body["kpis"]["created"] == 2 and body["kpis"]["delivered"] == 1
    assert body["kpis"]["claim_rate"] == pytest.approx(0.5) and body["kpis"]["failed_actions"] == 1
    assert set(body["kpis"]["prev"]) == {"created", "delivered", "claim_rate", "failed_actions"}
    assert len(body["trend"]) == 14
    today = datetime.now(timezone.utc).date().isoformat()
    assert body["trend"][-1]["day"] == today
    assert set(body["trend"][0]) == {"day", "created", "delivered"}
