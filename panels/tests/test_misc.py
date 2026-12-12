"""Config loading, i18n catalogues, migrations, CLI, chart and overview rendering."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa

from panels.config import ConfigError, load_config, read_secret

ROOT = Path(__file__).resolve().parent.parent


# ── config ───────────────────────────────────────────────────────────────────────────────────────
def test_secrets_only_from_files(tmp_path):
    f = tmp_path / "db"
    f.write_text("s3cr3t-value\n")
    env = {"DB_PASSWORD_FILE": str(f), "DB_PASSWORD": "from-env-must-be-ignored", "PANELS_ENV": "test"}
    assert read_secret("DB_PASSWORD", env) == "s3cr3t-value"
    cfg = load_config(environ={"PANELS_ENV": "test", "DB_PASSWORD": "plain"})
    assert cfg.db_password is None
    assert "s3cr3t" not in repr(load_config(environ=env)) and "s3cr3t" not in str(load_config(environ=env).database_url())


def test_production_fails_fast_without_values_in_message(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_config(required=("DB_PASSWORD", "SECRET_KEY", "FERNET_KEY"), environ={})
    assert "DB_PASSWORD_FILE" in str(exc.value) and "SECRET_KEY_FILE" in str(exc.value)
    empty = tmp_path / "empty"
    empty.write_text("\n")
    with pytest.raises(ConfigError, match="empty"):
        load_config(environ={"SECRET_KEY_FILE": str(empty)})
    with pytest.raises(ConfigError, match="cannot be read"):
        load_config(environ={"SECRET_KEY_FILE": str(tmp_path / "missing")})


def test_dev_mode_ephemeral_keys_and_flags():
    cfg = load_config(required=("SECRET_KEY", "FERNET_KEY"), environ={
        "PANELS_ENV": "development", "TRUSTED_PROXIES": "1", "REQUIRE_CLIENT_CERT": "0",
        "PANEL_BASE_URL": "https://waf.internal/", "WAF_KEY_ID": "k2026a"})
    assert cfg.secret_key and len(cfg.fernet_keys) == 1 and cfg.trusted_proxies == 1
    assert cfg.require_client_cert is False and cfg.base_url == "https://waf.internal" and cfg.waf_key_id == "k2026a"
    with pytest.raises(ConfigError):
        load_config(environ={"PANELS_ENV": "test", "REQUIRE_CLIENT_CERT": "maybe"})
    with pytest.raises(ConfigError):
        load_config(environ={"PANELS_ENV": "test", "WAF_KEY_ID": "../etc"})


def test_production_cookie_flags(panel_config):
    from panels.waf_panel.app import create_app

    app = create_app(panel_config.with_overrides(env="production"))
    assert app.config["SESSION_COOKIE_SECURE"] and app.config["SESSION_COOKIE_NAME"].startswith("__Host-")
    assert app.config["SESSION_COOKIE_HTTPONLY"]
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Strict"  # INFRA_V2 §3


def test_proxy_fix_and_base_url_origin(app, panel_config, signed_in):
    from panels.waf_panel.app import create_app

    behind = create_app(panel_config.with_overrides(trusted_proxies=1, base_url="https://waf.internal"))
    c = behind.test_client()
    h = {"X-Client-Verify": "SUCCESS", "X-Forwarded-Proto": "https", "X-Forwarded-For": "10.66.0.10",
         "Origin": "https://waf.internal"}
    r = c.post("/login", data={}, headers=h)
    assert r.status_code == 400  # passed same-origin, stopped by CSRF
    r = c.post("/login", data={}, headers={**h, "Origin": "http://localhost"})
    assert r.status_code == 403


# ── i18n ─────────────────────────────────────────────────────────────────────────────────────────
def test_catalogues_have_same_keys_and_cover_templates():
    pl = json.loads((ROOT / "i18n" / "pl.json").read_text())
    en = json.loads((ROOT / "i18n" / "en.json").read_text())
    assert set(pl) == set(en)
    used: set[str] = set()
    for path in list((ROOT / "common").rglob("*.html")) + list((ROOT / "waf_panel").rglob("*.html")):
        used |= set(re.findall(r"""\bt\(\s*["']([a-z0-9_.]+)["']""", path.read_text()))
    for path in list((ROOT / "common").rglob("*.py")) + list((ROOT / "waf_panel").rglob("*.py")):
        text = path.read_text()
        used |= set(re.findall(r"""(?:flash|DraftError)\(\s*["']([a-z0-9_.]+)["']""", text))
        used |= set(re.findall(r'"((?:auth\.error|auth\.password|errors|stepup)\.[a-z0-9_.]+)"', text))
    dynamic = {f"role.{r}" for r in ("owner", "operator", "viewer")} | {f"kind.{k}" for k in ("weakening", "tightening", "neutral")}
    dynamic |= {f"limit.{k}{s}" for k in ("rps", "burst", "conn", "body_kb") for s in ("", "_help")}
    dynamic |= {f"apps.{f}{s}" for f in ("public_paths", "deny_paths", "never_deceive") for s in ("", "_help")}
    dynamic |= {f"limit.short.{k}" for k in ("rps", "burst", "conn", "body_kb")}
    dynamic |= {f"action.{a}" for a in ("allow", "log", "deceive", "challenge", "block")}
    dynamic |= {f"events.did_{a}" for a in ("allow", "log", "deceive", "challenge", "block")}
    dynamic |= {f"mode.{m}" for m in ("monitor", "challenge", "deceive", "enforce")}
    missing = sorted(k for k in (used | dynamic) if k not in en and not k.endswith("."))
    assert missing == []


# ── migrations ───────────────────────────────────────────────────────────────────────────────────
def test_migrate_is_idempotent_and_matches_models(engine):
    from panels import migrate
    from panels.common.extensions import db

    assert migrate.upgrade(engine) == ["waf", "infra"]  # both trees (the infra admin added schema infra)
    assert migrate.current(engine)["waf"] == "waf_0001"
    insp = sa.inspect(engine)
    for table in db.metadata.sorted_tables:
        if table.schema != "waf":
            continue
        live = {c["name"] for c in insp.get_columns(table.name, schema="waf")}
        assert live == {c.name for c in table.columns}, table.name


def test_public_has_no_access(engine):
    with engine.connect() as conn:
        rows = conn.execute(sa.text(
            "SELECT count(*) FROM information_schema.role_table_grants WHERE table_schema = 'waf' AND grantee = 'PUBLIC'"
        )).scalar()
    assert rows == 0


# ── CLI ──────────────────────────────────────────────────────────────────────────────────────────
def test_create_owner_never_prints_secrets(app, capsys):
    from panels.common import cli

    answers = iter(["a long owner password", "a long owner password"])
    assert cli.create_owner(app, "Boss@Example.test", prompt=lambda _: next(answers)) == 0
    out = capsys.readouterr()
    assert "a long owner password" not in out.out + out.err and "boss@example.test" in out.out
    answers = iter(["short", "short"])
    assert cli.create_owner(app, "x@example.test", prompt=lambda _: next(answers)) == 2
    assert cli.create_owner(app, "boss@example.test", prompt=lambda _: "irrelevant password") == 1
    assert cli.reset_totp(app, "boss@example.test") == 0


# ── chart and overview ───────────────────────────────────────────────────────────────────────────
def test_chart_geometry():
    from panels.waf_panel import chart

    rows = [{"label": f"{h:02d}", "hour": f"{h:02d}:00", "allow": 100 * h, "log": 10, "deceive": 5 if h % 2 else 0}
            for h in range(12)]
    out = chart.build(rows)
    assert out["grid"][0]["label"] == "0" and len(out["grid"]) == 5
    series_order = [s.series for s in out["shapes"][:3]]
    assert series_order[:2] == ["log", "allow"] or series_order[0] in chart.SERIES
    assert all(s.kind == "path" for s in out["shapes"] if s.title.startswith("11:00 · deceive"))
    assert any("(" in s.title and "%" in s.title for s in out["shapes"])
    assert [d["text"] for d in out["direct"]] == ["allow", "log", "deceive"]
    assert chart.build([])["empty"] is True


def test_overview_renders_with_events(app, engine, signed_in):
    from panels.waf_panel.models import Event

    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        for i, action in enumerate(["allow", "allow", "log", "deceive", "block"]):
            conn.execute(sa.insert(Event.__table__).values(stream_id=f"{i}-0", ts=now, schema=2, client_ip="203.0.113.9",
                                                           mode="deceive", action=action, app="hub",
                                                           rule_ids=["WAF-1001"], would="deceive" if action == "log" else None))
    b, _, _ = signed_in("viewer")
    html = b.get("/").get_data(as_text=True)
    assert 'class="chart-plot"' in html and "<title>" in html and 'class="seg is-allow"' in html
    assert "WAF-1001" in html and "style=" not in html
