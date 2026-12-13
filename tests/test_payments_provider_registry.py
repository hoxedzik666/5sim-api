from __future__ import annotations

import pytest
from sqlalchemy import event

from app.extensions import db
from app.models import Integration
from app.services.payments import PaymentsDisabled, ProviderUnavailable
from app.services.payments.providers import moneropay, registry


def _integration(name, *, provider="moneropay", status="active"):
    return Integration(name=name, provider=provider, status=status, base_url="https://unused.invalid")


def test_registry_refuses_disabled_payments(app):
    with app.app_context(), pytest.raises(PaymentsDisabled):
        registry.active()


def test_registry_selects_config_with_only_select_and_no_io(app, monkeypatch):
    monkeypatch.setitem(app.config, "PAYMENTS_ENABLED", True)

    def refuse_http(*args, **kwargs):
        pytest.fail("registry tried to call MoneroPay")

    monkeypatch.setattr(moneropay, "provider_request", refuse_http)
    with app.app_context():
        with pytest.raises(ProviderUnavailable, match="provider_not_configured"):
            registry.select_integration()
        first = _integration("One")
        db.session.add_all([first, _integration("Inactive", status="paused"), _integration("Other", provider="coingecko")])
        db.session.flush()
        first_id = first.id
        db.session.add(_integration("Unflushed"))

        statements = []

        def capture(conn, cursor, statement, params, context, executemany):
            statements.append(statement)

        engine = db.engine
        event.listen(engine, "before_cursor_execute", capture)
        try:
            assert registry.select_integration().id == first_id
            assert registry.active().id == "moneropay"
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert len(statements) == 2 and all(statement.lstrip().startswith("SELECT ") for statement in statements)


def test_registry_refuses_ambiguous_default_but_reuses_pinned_configuration(app, monkeypatch):
    monkeypatch.setitem(app.config, "PAYMENTS_ENABLED", True)
    with app.app_context():
        active = _integration("One")
        paused = _integration("Paused", status="paused")
        other = _integration("Other", provider="coingecko")
        db.session.add_all([active, paused, other, _integration("Two")])
        db.session.flush()
        with pytest.raises(ProviderUnavailable, match="provider_ambiguous"):
            registry.select_integration()
        monkeypatch.setitem(app.config, "PAYMENTS_ENABLED", False)
        pinned = registry.active(active.id)
        with pytest.raises(PaymentsDisabled):
            pinned.create_invoice(amount_atomic=1, reference="HB-1234")
        for id_ in (paused.id, other.id, 1000000, True):
            with pytest.raises(ProviderUnavailable, match="provider_integration_unavailable"):
                registry.active(id_)


def test_moneropay_integration_base_url_not_editable(app, admin):
    response = admin.post("/api/v1/integrations", json={
        "name": "MoneroPay", "provider": "moneropay", "base_url": "https://stored.invalid",
        "health_path": "/transfer", "auth_type": "bearer",
    })
    assert response.status_code == 201
    result = response.get_json()
    assert result["base_url"] == result["health_path"] == ""
    assert result["auth_type"] == "none"
    patched = admin.patch(f"/api/v1/integrations/{result['id']}", json={"base_url": "https://other.invalid"})
    assert patched.status_code == 200 and patched.get_json()["base_url"] == ""
