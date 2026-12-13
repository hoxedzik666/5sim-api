from __future__ import annotations

import pytest

from app import create_app
from app.bot.telegram import BotApi, BotConfigurationError
from app.common import crypto
from app.config import TestConfig
from app.extensions import db
from app.models import AppSetting, Integration, SecretRef
from app.services import outbound


def _config(**kwargs):
    return type("BotTestConfig", (TestConfig,), {
        "HUB_ROLE": "bot", "PUBLIC_BASE_URL": "https://shop.invalid",
        "APP_ENCRYPTION_KEY": crypto.generate_key(), **kwargs,
    })


def test_bot_role_has_no_http_blueprints():
    app = create_app(_config())
    assert set(app.blueprints) == set()
    assert {rule.endpoint for rule in app.url_map.iter_rules()} == {"static"}


@pytest.mark.parametrize(("settings", "message"), [
    ({"PUBLIC_BASE_URL": ""}, "PUBLIC_BASE_URL"),
    ({"PUBLIC_BASE_URL": "http://shop.invalid", "APP_ENV": "production"}, "PUBLIC_BASE_URL"),
    ({"APP_ENCRYPTION_KEY": ""}, "APP_ENCRYPTION_KEY"),
])
def test_bot_role_requires_its_local_configuration(settings, message):
    with pytest.raises(RuntimeError, match=message):
        _config(**settings)().validate()


def test_bot_run_cli_refuses_panel_role(app):
    result = app.test_cli_runner().invoke(args=["bot", "run", "--once"])
    assert result.exit_code == 1 and "HUB_ROLE=bot" in result.output


def test_bot_status_only_reports_progress(app, monkeypatch):
    synthetic = "123456789:" + "x" * 36
    monkeypatch.setitem(app.config, "BOT_TELEGRAM_TOKEN", synthetic)
    result = app.test_cli_runner().invoke(args=["bot", "status"])
    assert result.exit_code == 0 and "fence=0" in result.output
    assert synthetic not in result.output


def test_bot_api_uses_active_telegram_secret_when_environment_token_missing(app, monkeypatch):
    synthetic = "123456789:" + "x" * 36
    with app.app_context():
        secret = SecretRef(name="merchant bot", ciphertext=crypto.encrypt(synthetic))
        integration = Integration(name="Merchant", provider="telegram_bot", secret=secret)
        db.session.add(integration)
        db.session.flush()
        db.session.add(AppSetting(key="bot.integration_id", value=integration.id))
        db.session.commit()
        monkeypatch.setattr(outbound, "telegram_call", lambda token, *a, **k: outbound.CheckResult(
            token == synthetic, 200, 1, "ok", [],
        ))
        assert BotApi.from_config().get_updates(None, 0).kind == "ok"
        integration.status = "paused"
        db.session.commit()
        with pytest.raises(BotConfigurationError, match="bot_not_configured"):
            BotApi.from_config()
