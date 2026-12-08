"""Restart flow (D2): owner + fresh in-form TOTP + confirm, audit before and after, infra-status errors."""

from __future__ import annotations

import pytest

from panels.infra_admin.tests.support import audit_rows
from panels.tests.conftest import totp_code


def restart(b, service, code, confirm=None, follow=True):
    return b.post(f"/services/{service}/restart", {"confirm": service if confirm is None else confirm,
                                                    "stepup_code": code}, follow_redirects=follow)


def test_owner_restart_sends_actor_and_request_id_and_is_audited(infra_app, engine, infra_signed_in, fake_status):
    b, user, secret = infra_signed_in("owner")
    r = b.c.post("/services/web/restart", data={"confirm": "web", "stepup_code": totp_code(secret, 0),
                                                "csrf_token": b.token()},
                 headers={"X-Request-Id": "rid-abc123"}, follow_redirects=True)
    assert r.status_code == 200 and "Restart zlecony" in r.get_data(as_text=True)
    posts = fake_status.posts()
    assert len(posts) == 1
    post = posts[0]
    assert post["path"] == "/v1/restart/web"
    assert post["body"] == {"actor": user.email, "request_id": "rid-abc123"}
    assert post["headers"]["Authorization"].startswith("Bearer ")
    assert post["headers"].get("X-Request-Id") == "rid-abc123"
    rows = audit_rows(engine, "infra.restart")
    assert [r.action for r in rows] == ["infra.restart_requested", "infra.restart"]
    assert rows[1].after == {"service": "web", "outcome": "restarted", "http_status": 202}
    assert rows[1].actor_label == user.email and rows[1].target == "service:web"
    assert rows[1].request_id == "rid-abc123"


def test_operator_gets_403_and_nothing_is_sent(infra_app, engine, infra_signed_in, fake_status):
    b, _, secret = infra_signed_in("operator")
    assert restart(b, "web", totp_code(secret, 0), follow=False).status_code == 403
    assert fake_status.posts() == [] and audit_rows(engine, "infra.restart") == []


def test_replayed_totp_is_refused(infra_app, engine, infra_signed_in, fake_status):
    b, _, secret = infra_signed_in("owner")
    code = totp_code(secret, 0)
    restart(b, "web", code)
    html = restart(b, "shop", code).get_data(as_text=True)
    assert "świeżego kodu" in html or "kodu" in html
    assert [p["path"] for p in fake_status.posts()] == ["/v1/restart/web"]
    outcomes = [r.after["outcome"] for r in audit_rows(engine, "infra.restart") if r.action == "infra.restart"]
    assert outcomes == ["restarted", "stepup_failed"]


def test_login_code_cannot_be_reused_for_restart(infra_app, infra_signed_in, fake_status):
    b, _, secret = infra_signed_in("owner")  # signed in with step -1
    restart(b, "web", totp_code(secret, -1))
    assert fake_status.posts() == []


def test_open_stepup_window_is_not_enough(infra_app, engine, infra_signed_in, fake_status):
    b, _, secret = infra_signed_in("owner")
    assert b.post("/stepup", {"code": totp_code(secret, 0), "next": "/"}).status_code == 302
    restart(b, "web", "")
    assert fake_status.posts() == []
    assert audit_rows(engine, "infra.restart")[-1].after["outcome"] == "stepup_failed"


def test_confirmation_is_required(infra_app, infra_signed_in, fake_status):
    b, _, secret = infra_signed_in("owner")
    html = restart(b, "web", totp_code(secret, 0), confirm="").get_data(as_text=True)
    assert "potwierdzenie restartu" in html
    restart(b, "web", totp_code(secret, 0), confirm="shop")
    assert fake_status.posts() == []


@pytest.mark.parametrize("service", ["db", "infra-status", "socket-proxy", "waf-db", "..%2Fx", "Web"])
def test_services_outside_the_allow_list_are_refused_locally(infra_app, infra_signed_in, fake_status, service):
    b, _, secret = infra_signed_in("owner")
    r = restart(b, service, totp_code(secret, 0))
    assert r.status_code in (200, 404)
    assert fake_status.posts() == []


@pytest.mark.parametrize(("status", "error", "message"), [
    (403, "service_not_allowed", "nie zezwala"),
    (403, "restarts_disabled", "wyłączone"),
    (404, "unknown_service", "nie znalazł"),
    (409, "ambiguous_service", "więcej niż jeden"),
    (502, "docker_unavailable", "Dockerem"),
    (500, "<script>", "Restart nie powiódł się"),
])
def test_infra_status_refusals_are_shown_and_audited(infra_app, engine, infra_signed_in, fake_status, status, error,
                                                     message):
    fake_status.restart_reply = (status, {"error": error})
    b, _, secret = infra_signed_in("owner")
    r = restart(b, "worker", totp_code(secret, 0))
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert message in html and "<script>" not in html
    result = audit_rows(engine, "infra.restart")[-1]
    expected = error if error != "<script>" else f"http_{status}"
    assert result.after == {"service": "worker", "outcome": expected, "http_status": status}


def test_unreachable_infra_status_is_audited(infra_app, engine, infra_signed_in, fake_status):
    b, _, secret = infra_signed_in("owner")
    b.token()
    fake_status.stop()
    r = restart(b, "web", totp_code(secret, 0))
    assert r.status_code == 200 and "niedostępny" in r.get_data(as_text=True)
    result = audit_rows(engine, "infra.restart")[-1]
    assert result.after == {"service": "web", "outcome": "unreachable", "http_status": None}


def test_csrf_and_same_origin_on_restart(infra_app, infra_signed_in, fake_status):
    b, _, secret = infra_signed_in("owner")
    assert b.post("/services/web/restart", {"confirm": "web", "stepup_code": totp_code(secret, 0)},
                  csrf=False).status_code == 400
    r = b.c.post("/services/web/restart", data={"confirm": "web", "stepup_code": totp_code(secret, 0),
                                                "csrf_token": b.token()}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert fake_status.posts() == []
