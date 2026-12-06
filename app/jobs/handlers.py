"""Job handlers. Each returns a small JSON-able dict (no secrets) or raises to trigger a retry."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import timedelta
from decimal import Decimal
from typing import Any

from flask import current_app

from app.common import audit
from app.extensions import db
from app.jobs.core import PermanentJobError, create_job, handler, now, push
from app.models import (
    Alert,
    AppSetting,
    Budget,
    DeliveryLink,
    Integration,
    Job,
    Monitor,
    MonitorCheck,
    NotificationChannel,
    ProductAction,
    UsageRecord,
)
from app.services import outbound

SEVERITY_ORDER = {"info": 0, "warning": 1, "critical": 2}


def _setting(key: str, default: Any) -> Any:
    row = db.session.get(AppSetting, key)
    return row.value if row is not None else default


def _record_call_usage(integration: Integration, metric: str = "api_call") -> None:
    unit = integration.cost_per_call or Decimal(0)
    db.session.add(UsageRecord(integration_id=integration.id, project_id=integration.project_id, metric=metric,
                               quantity=Decimal(1), unit_cost=unit, cost=unit, currency=integration.currency,
                               source="job"))


def open_alert(source_type: str, source_id: int | None, title: str, message: str, severity: str = "warning") -> Alert | None:
    existing = db.session.scalar(db.select(Alert).where(
        Alert.source_type == source_type, Alert.source_id == source_id, Alert.status != "resolved"))
    if existing is not None:
        return None
    alert = Alert(source_type=source_type, source_id=source_id, title=title[:200], message=message[:1000],
                  severity=severity, status="open")
    db.session.add(alert)
    db.session.flush()
    audit.record("alert.opened", "alert", alert.id, {"source": source_type, "severity": severity}, actor_label="system")
    return alert


def resolve_alerts(source_type: str, source_id: int | None) -> int:
    alerts = db.session.scalars(db.select(Alert).where(
        Alert.source_type == source_type, Alert.source_id == source_id, Alert.status != "resolved")).all()
    for alert in alerts:
        alert.status = "resolved"
        alert.resolved_at = now()
        audit.record("alert.resolved", "alert", alert.id, {"auto": True}, actor_label="system")
    return len(alerts)


def notify_later(alert: Alert) -> None:
    job, created = create_job("alert.notify", {"alert_id": alert.id}, idempotency_key=f"notify:{alert.id}:{alert.severity}")
    db.session.commit()
    if created:
        push(job)


@handler("integration.test", timeout=60, max_attempts=1, manual=True, permission="integrations.test")
def integration_test(params: dict[str, Any], job: Job) -> dict[str, Any]:
    integration = db.session.get(Integration, int(params["integration_id"]))
    if integration is None:
        raise PermanentJobError("integration_not_found")
    result = outbound.test_integration(integration)
    integration.last_tested_at = now()
    integration.last_test_ok = result.ok
    integration.last_test_message = result.message
    if integration.provider == "telegram_bot" and result.ok and result.data:
        integration.attributes = {**(integration.attributes or {}),
                                  "bot_username": result.data.get("username", ""),
                                  "bot_id": result.data.get("id")}
    _record_call_usage(integration)
    audit.record("integration.tested", "integration", integration.id, {"ok": result.ok}, actor_label="system")
    db.session.commit()
    return result.as_dict()


TEST_MESSAGE = "Delivery Hub: test message {stamp}"


@handler("integration.send_test", timeout=60, max_attempts=1, manual=False, permission="integrations.test")
def integration_send_test(params: dict[str, Any], job: Job) -> dict[str, Any]:
    """Send one real test message: a Telegram bot message, or a signed `test.ping` webhook.

    The result carries {ok, status_code, message}; never the token, the secret or the URL.
    """
    import requests

    integration = db.session.get(Integration, int(params["integration_id"]))
    if integration is None:
        raise PermanentJobError("integration_not_found")
    secret = outbound.integration_secret(integration)
    if not secret:
        raise PermanentJobError("missing_secret: add the token or signing secret to this integration")
    stamp = now().isoformat(timespec="seconds")
    if integration.provider == "telegram_bot":
        chat_id = str(params.get("chat_id") or (integration.attributes or {}).get("default_chat_id") or "").strip()
        if not chat_id:
            raise PermanentJobError("chat_id_required")
        sent = outbound.telegram_call(secret, "sendMessage",
                                      {"chat_id": chat_id, "text": TEST_MESSAGE.format(stamp=stamp)})
        ok, status_code, message = sent.ok, sent.status_code, sent.message
    elif integration.provider == "generic_rest":
        if not integration.base_url:
            raise PermanentJobError("invalid_integration: a webhook needs a URL")
        url = integration.base_url.rstrip("/") + str(params.get("path") or "")
        body = json.dumps({"event": "test.ping", "integration_id": integration.id, "sent_at": stamp}).encode()
        try:
            resp = outbound.post_webhook(url, body, secret, delivery_id=f"test:{job.id}")
        except outbound.BlockedDestination as exc:
            raise PermanentJobError(str(exc)) from None
        except requests.RequestException as exc:
            ok, status_code, message = False, None, type(exc).__name__
        else:
            ok, status_code = 200 <= resp.status_code < 300, resp.status_code
            message = f"HTTP {resp.status_code}"
    else:
        raise PermanentJobError("not_supported")
    _record_call_usage(integration)
    audit.record("integration.test_sent", "integration", integration.id, {"ok": ok}, actor_label="system")
    db.session.commit()
    return {"ok": ok, "status_code": status_code, "message": message[:300]}


@handler("bot.sync", timeout=60, max_attempts=2, manual=True, permission="bots.write")
def bot_sync(params: dict[str, Any], job: Job) -> dict[str, Any]:
    integration = db.session.get(Integration, int(params["integration_id"]))
    if integration is None or integration.provider != "telegram_bot":
        raise PermanentJobError("bot_not_found")
    token = outbound.integration_secret(integration)
    if not token:
        raise PermanentJobError("missing_secret: add the bot token to this integration")
    me = outbound.telegram_call(token, "getMe")
    hook = outbound.telegram_call(token, "getWebhookInfo")
    attrs = dict(integration.attributes or {})
    if me.ok and me.data:
        attrs.update(bot_username=me.data.get("username", ""), bot_id=me.data.get("id"),
                     can_join_groups=me.data.get("can_join_groups"))
    if hook.ok and hook.data is not None:
        attrs.update(
            webhook_set=bool(hook.data.get("url")),
            webhook_host=(hook.data.get("url") or "").split("/")[2] if hook.data.get("url") else "",
            pending_update_count=hook.data.get("pending_update_count", 0),
            last_error_message=str(hook.data.get("last_error_message", ""))[:200],
            last_error_date=hook.data.get("last_error_date"),
        )
    attrs["synced_at"] = now().isoformat()
    integration.attributes = attrs
    integration.last_tested_at = now()
    integration.last_test_ok = me.ok
    integration.last_test_message = me.message
    _record_call_usage(integration)
    _record_call_usage(integration)
    db.session.commit()
    return {"ok": me.ok and hook.ok, "message": me.message if not me.ok else hook.message}


@handler("monitor.check", timeout=60, max_attempts=1)
def monitor_check(params: dict[str, Any], job: Job) -> dict[str, Any]:
    monitor = db.session.get(Monitor, int(params["monitor_id"]))
    if monitor is None or not monitor.enabled:
        return {"skipped": True}
    if monitor.kind == "integration" and monitor.integration is not None:
        result = outbound.test_integration(monitor.integration)
        _record_call_usage(monitor.integration, "health_check")
    else:
        result = outbound.http_check(monitor.target, expected_status=monitor.expected_status, timeout=monitor.timeout_s)
    db.session.add(MonitorCheck(monitor_id=monitor.id, ok=result.ok, status_code=result.status_code,
                                latency_ms=result.latency_ms, message=result.message))
    monitor.last_checked_at = now()
    alert = None
    if result.ok:
        monitor.consecutive_failures = 0
        monitor.last_status = "up"
        resolve_alerts("monitor", monitor.id)
    else:
        monitor.consecutive_failures += 1
        monitor.last_status = "down"
        if monitor.consecutive_failures >= monitor.failure_threshold:
            alert = open_alert("monitor", monitor.id, f"{monitor.name} is down",
                               f"{monitor.consecutive_failures} failed checks; last: {result.message}", "critical")
    db.session.commit()
    if alert is not None:
        notify_later(alert)
    return result.as_dict()


@handler("alert.notify", timeout=60, max_attempts=3)
def alert_notify(params: dict[str, Any], job: Job) -> dict[str, Any]:
    alert = db.session.get(Alert, int(params["alert_id"]))
    if alert is None:
        return {"skipped": True}
    query = db.select(NotificationChannel).where(NotificationChannel.enabled.is_(True))
    if params.get("channel_id"):
        query = query.where(NotificationChannel.id == int(params["channel_id"]))
    channels = db.session.scalars(query).all()
    sent, failed = 0, 0
    text = f"[{alert.severity.upper()}] {alert.title}\n{alert.message}"
    for ch in channels:
        if SEVERITY_ORDER.get(alert.severity, 1) < SEVERITY_ORDER.get(ch.min_severity, 1):
            continue
        try:
            if ch.kind == "email":
                outbound.send_email(ch.target, f"Operations Hub: {alert.title}", text)
            elif ch.kind == "telegram_bot":
                integration = db.session.get(Integration, ch.integration_id) if ch.integration_id else None
                token = outbound.integration_secret(integration) if integration else None
                if not token:
                    raise RuntimeError("bot_token_missing")
                res = outbound.telegram_call(token, "sendMessage", {"chat_id": ch.target, "text": text[:4000]})
                if not res.ok:
                    raise RuntimeError(res.message)
            sent += 1
        except Exception:
            failed += 1
    if failed and not sent:
        raise RuntimeError(f"all {failed} channel(s) failed")
    return {"sent": sent, "failed": failed}


def budget_spend(budget: Budget, period_start=None) -> Decimal:
    start = period_start or now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    query = db.select(db.func.coalesce(db.func.sum(UsageRecord.cost), 0)).where(
        UsageRecord.occurred_at >= start, UsageRecord.currency == budget.currency)
    if budget.scope == "project":
        query = query.where(UsageRecord.project_id == budget.scope_id)
    elif budget.scope == "integration":
        query = query.where(UsageRecord.integration_id == budget.scope_id)
    return Decimal(db.session.scalar(query) or 0)


def _budget_critical_since(budget_id: int, since) -> bool:
    return db.session.scalar(db.select(db.func.count(Alert.id)).where(
        Alert.source_type == "budget", Alert.source_id == budget_id, Alert.severity == "critical",
        Alert.opened_at >= since)) > 0


def _escalate_budget_alert(budget_id: int, title: str, message: str) -> Alert | None:
    """Raise the open warning to critical (and notify again), or open a new critical alert."""
    existing = db.session.scalar(db.select(Alert).where(
        Alert.source_type == "budget", Alert.source_id == budget_id, Alert.status != "resolved"))
    if existing is None:
        return open_alert("budget", budget_id, title, message, "critical")
    if existing.severity == "critical":
        return None
    existing.severity, existing.title, existing.message = "critical", title[:200], message[:1000]
    audit.record("alert.escalated", "alert", existing.id, {"severity": "critical"}, actor_label="system")
    return existing


@handler("budget.evaluate", timeout=120, max_attempts=2)
def budget_evaluate(params: dict[str, Any], job: Job) -> dict[str, Any]:
    current = now()
    period = current.strftime("%Y-%m")
    period_start = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    alerts = []
    for budget in db.session.scalars(db.select(Budget)).all():
        if not budget.limit_amount:
            continue
        spend = budget_spend(budget, period_start)
        if spend * 100 < budget.limit_amount * budget.alert_threshold_pct:
            continue
        pct = int(spend * 100 / budget.limit_amount)
        severity = "critical" if pct >= 100 else "warning"
        title = f"Budget {budget.name} at {pct}%"
        message = f"Spent {spend} {budget.currency} of {budget.limit_amount} in {period}"
        alert = None
        if budget.last_alerted_period != period:
            alert = open_alert("budget", budget.id, title, message, severity)
            budget.last_alerted_period = period
        elif severity == "critical" and not _budget_critical_since(budget.id, period_start):
            # One warning per month, plus one escalation when the limit itself is exceeded.
            alert = _escalate_budget_alert(budget.id, title, message)
        if alert:
            alerts.append(alert)
    db.session.commit()
    for alert in alerts:
        notify_later(alert)
    return {"alerts": len(alerts)}


@handler("maintenance.prune", timeout=300, max_attempts=2)
def maintenance_prune(params: dict[str, Any], job: Job) -> dict[str, Any]:
    checks_days = int(_setting("retention.monitor_checks_days", 30))
    jobs_days = int(_setting("retention.jobs_days", 90))
    current = now()
    removed_checks = db.session.execute(
        db.delete(MonitorCheck).where(MonitorCheck.checked_at < current - timedelta(days=checks_days))).rowcount  # type: ignore[attr-defined]
    removed_jobs = db.session.execute(
        db.delete(Job).where(Job.finished_at.is_not(None), Job.finished_at < current - timedelta(days=jobs_days),
                             Job.id != job.id)).rowcount  # type: ignore[attr-defined]
    audit.record("maintenance.pruned", "system", "", {"monitor_checks": removed_checks, "jobs": removed_jobs},
                 actor_label="system")
    db.session.commit()
    return {"monitor_checks": removed_checks, "jobs": removed_jobs}


@handler("backup.create", timeout=600, max_attempts=1, manual=True, permission="settings.manage")
def backup_create(params: dict[str, Any], job: Job) -> dict[str, Any]:
    pg_dump = shutil.which("pg_dump")
    if not pg_dump:
        raise RuntimeError("pg_dump_not_available: use scripts/backup.sh on the host")
    backup_dir = current_app.config["BACKUP_DIR"]
    os.makedirs(backup_dir, mode=0o700, exist_ok=True)
    url = db.engine.url
    name = f"hub_{now().strftime('%Y%m%d_%H%M%S')}.dump"
    path = os.path.join(backup_dir, name)
    env = {**os.environ, "PGPASSWORD": url.password or ""}
    cmd = [pg_dump, "-Fc", "-h", url.host or "localhost", "-p", str(url.port or 5432), "-U", url.username or "",
           "-f", path, url.database or ""]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=540, check=False)  # noqa: S603 (fixed argv, no shell)  # nosec B603
    if proc.returncode != 0:
        raise RuntimeError(f"pg_dump_failed: exit {proc.returncode}")
    os.chmod(path, 0o600)
    audit.record("backup.created", "backup", name, {"size": os.path.getsize(path)}, actor_label="system")
    db.session.commit()
    return {"file": name, "size": os.path.getsize(path)}


# ── Delivery Hub (ADR-009) ───────────────────────────────────────────────────
_PLACEHOLDER = re.compile(r"\{(product|delivery_id|note|claimed_at)\}")


def _render_message(template: str, values: dict[str, str]) -> str:
    """Only fixed placeholders are substituted (no str.format: no attribute access or padding tricks)."""
    return _PLACEHOLDER.sub(lambda m: values.get(m.group(1), ""), template)[:4000]


def _buyer_message(body: str) -> str | None:
    try:
        data = json.loads(body)
    except ValueError:
        return None
    message = data.get("buyer_message") if isinstance(data, dict) else None
    return message.strip()[:2000] if isinstance(message, str) and message.strip() else None


@handler("delivery.action", timeout=60, max_attempts=5)
def delivery_action(params: dict[str, Any], job: Job) -> dict[str, Any]:
    from app.services import delivery

    link = db.session.get(DeliveryLink, params.get("link_id"))
    action = db.session.get(ProductAction, params.get("action_id"))
    if link is None or action is None:
        raise PermanentJobError("not_found: link or action was deleted")
    integration = action.integration
    values = {"product": link.product.name, "delivery_id": str(link.id), "note": link.note,
              "claimed_at": link.claimed_at.isoformat() if link.claimed_at else ""}
    try:
        secret = outbound.integration_secret(integration)
        message: str | None = None
        if action.kind == "webhook":
            if integration.provider != "generic_rest" or not integration.base_url:
                raise PermanentJobError("invalid_integration: a webhook needs a generic REST integration with a URL")
            if not secret:
                raise PermanentJobError("missing_secret: add a signing secret to this integration")
            url = integration.base_url.rstrip("/") + str(action.config.get("path", ""))
            body = json.dumps({"event": "delivery.claimed", "delivery_id": link.id, "action_id": action.id,
                               "product": {"id": link.product_id, "name": link.product.name}, "note": link.note,
                               "claimed_at": values["claimed_at"]}).encode()
            try:
                resp = outbound.post_webhook(url, body, secret, delivery_id=f"{link.id}:{action.id}")
            except outbound.BlockedDestination as exc:
                raise PermanentJobError(str(exc)) from None
            if resp.status_code >= 400:
                error = f"webhook returned HTTP {resp.status_code}"
                if resp.status_code < 500 and resp.status_code not in (408, 429):
                    raise PermanentJobError(error)
                raise RuntimeError(error)
            if not 200 <= resp.status_code < 300:
                raise PermanentJobError(f"webhook returned HTTP {resp.status_code} (redirects are not followed)")
            message = _buyer_message(resp.body)
            result: dict[str, Any] = {"status_code": resp.status_code}
        else:  # telegram_message
            if integration.provider != "telegram_bot":
                raise PermanentJobError("invalid_integration: choose a Telegram bot integration")
            if not secret:
                raise PermanentJobError("missing_secret: add the bot token to this integration")
            text = _render_message(str(action.config.get("text", "")), values)
            sent = outbound.telegram_call(secret, "sendMessage", {"chat_id": action.config.get("chat_id"), "text": text})
            if not sent.ok:
                raise RuntimeError(f"telegram: {sent.message}")
            message = text
            result = {"status_code": sent.status_code}
        if action.show_result and message:
            delivery.append_result(link.id, message)
        audit.record("action.succeeded", "delivery_link", link.id, {"action_id": action.id, "kind": action.kind},
                     actor_label="system")
        db.session.commit()
        return {**result, "shown_to_buyer": bool(action.show_result and message)}
    except Exception as exc:
        db.session.rollback()
        audit.record("action.failed", "delivery_link", link.id,
                     {"action_id": action.id, "kind": action.kind, "attempt": job.attempts,
                      "error": type(exc).__name__}, actor_label="system")
        db.session.commit()
        raise


@handler("links.expire", timeout=120, max_attempts=2)
def links_expire(params: dict[str, Any], job: Job) -> dict[str, Any]:
    from app.services import delivery

    return {"expired": delivery.expire_due()}


@handler("stock.purge", timeout=300, max_attempts=2)
def stock_purge(params: dict[str, Any], job: Job) -> dict[str, Any]:
    from app.services import delivery

    return delivery.purge_delivered()


# ── Telegram account delivery (ADR-011) ─────────────────────────────────────

@handler("tg_generator", queue="telegram", timeout=1200, max_attempts=1,
         manual=False, permission="stock.write")
def tg_generator(params: dict[str, Any], job: Job) -> dict[str, Any] | None:
    """Log in to a freshly bought 5SIM number. 5SIM plays the operator: its SMS carries the code."""
    import time

    from app.extensions import db, get_redis
    from app.models import Product
    from app.services import delivery
    from app.services import fivesim as fsvc
    from app.services import telegram as tgsvc
    from app.services import tg_login_state as state

    product_id = params["product_id"]
    order_id = params["order_id"]
    phone = params["phone"]
    created_by = params.get("created_by")

    client = fsvc.FiveSimClient(current_app.config["FIVESIM_API_KEY"])
    product = db.session.get(Product, product_id)
    if not product:
        raise PermanentJobError(f"product {product_id} not found")

    r = get_redis()
    state.start(r, job.id, phone_tail=phone[-4:])
    dead_status = ""
    served: set[str] = set()

    def _on_stage(stage: str, **data: Any) -> None:
        state.set_stage(r, job.id, stage, **data)

    def _wait_sms(kind: str, timeout: int) -> str | None:
        nonlocal dead_status
        if kind != "code":
            return None  # a fresh 5SIM number has no 2FA password to answer with
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(5)
            data = client.check_order(order_id)
            if data.get("status") == "RECEIVED":
                for sms in reversed(data.get("sms") or []):
                    m = re.search(r"\b(\d{5,6})\b", sms.get("text", ""))
                    if m and m.group(1) not in served:
                        served.add(m.group(1))
                        return m.group(1)
            if data.get("status") in ("CANCELLED", "TIMEOUT", "BANNED"):
                dead_status = str(data.get("status"))
                return None
        return None

    try:
        session_string = tgsvc.run_login_flow(phone, current_app.config,
                                              on_stage=_on_stage, wait_input=_wait_sms)
    except Exception as exc:
        state.set_stage(r, job.id, "failed", error=getattr(exc, "code", "login_failed"))
        if dead_status:
            raise PermanentJobError(f"order {order_id} status: {dead_status}") from exc
        client.cancel_order(order_id)
        if isinstance(exc, tgsvc.LoginFailed):
            raise PermanentJobError(f"telegram login failed: {exc.code}") from exc
        raise

    try:
        item = delivery.add_tg_stock(product, f"5sim-{order_id}", phone, session_string, "", created_by)
        db.session.commit()
        # Encrypted backup file next to the account; never fatal (the account is already stored).
        delivery.store_session_backup(item, phone, session_string)
        client.finish_order(order_id)
    except Exception:
        client.cancel_order(order_id)
        state.set_stage(r, job.id, "failed", error="save_failed")
        raise
    state.set_stage(r, job.id, "done")
    return {"order_id": order_id}


@handler("tg_manual_login", queue="telegram", timeout=1800, max_attempts=1,
         manual=False, permission="stock.write")
def tg_manual_login(params: dict[str, Any], job: Job) -> dict[str, Any] | None:
    """Interactive login: this job requests the code itself and waits for the operator to type it.

    It holds a worker slot while waiting — intended, it runs on the dedicated `telegram` queue.
    Progress goes to Redis (`tg:login:<job id>`); the panel polls it and posts the answers back.
    """
    from app.extensions import db, get_redis
    from app.models import Product
    from app.services import delivery
    from app.services import telegram as tgsvc
    from app.services import tg_login_state as state

    product_id = params["product_id"]
    phone = params["phone"]
    created_by = params.get("created_by")

    product = db.session.get(Product, product_id)
    if not product:
        raise PermanentJobError(f"product {product_id} not found")

    r = get_redis()
    tail = phone[-4:]
    state.start(r, job.id, phone_tail=tail)
    password = ""

    def _on_stage(stage: str, **data: Any) -> None:
        state.set_stage(r, job.id, stage, **data)

    def _wait_input(kind: str, timeout: int) -> str | None:
        nonlocal password
        value = state.wait_input(r, job.id, kind, timeout)
        if kind == "password" and value:
            password = value  # kept only to store it encrypted with the account; never logged
        return value

    try:
        session_string = tgsvc.run_login_flow(phone, current_app.config,
                                              on_stage=_on_stage, wait_input=_wait_input)
    except tgsvc.LoginFailed as exc:
        state.set_stage(r, job.id, "failed", error=exc.code)
        raise PermanentJobError(f"telegram login failed: {exc.code}") from exc
    except Exception:
        state.set_stage(r, job.id, "failed", error="login_failed")
        raise
    finally:
        r.delete(state.input_key(job.id))

    try:
        item = delivery.add_tg_stock(product, f"manual-{tail}", phone, session_string, password, created_by)
        db.session.commit()
    except Exception:
        state.set_stage(r, job.id, "failed", error="save_failed")
        raise
    # Encrypted backup file next to the account; never fatal (the account is already stored).
    delivery.store_session_backup(item, phone, session_string)
    state.set_stage(r, job.id, "done")
    return {"phone": tail}  # masked


@handler("tg_import_session", queue="telegram", timeout=60, max_attempts=1,
         manual=False, permission="stock.write")
def tg_import_session(params: dict[str, Any], job: Job) -> dict[str, Any] | None:
    """Add an account from a session file (`session_path`) or a pasted session string.

    A pasted session string and the 2FA password are never in `params` (the job page shows those
    to anyone with `view`): they are stashed in Redis by the view and read once here.
    """
    from app.common.errors import ApiError
    from app.extensions import db, get_redis
    from app.models import Product
    from app.services import delivery, tg_sessions
    from app.services import telegram as tgsvc

    product_id = params["product_id"]
    phone = params.get("phone", "")
    session_path = params.get("session_path") or ""
    created_by = params.get("created_by")

    secrets_in = tg_sessions.take_import(get_redis(), job.id)
    password_2fa = secrets_in.get("password_2fa", "")

    if session_path:
        try:
            data = tg_sessions.read_session_file(tg_sessions.resolve(session_path, current_app.config))
        except ApiError as exc:
            raise PermanentJobError(f"session_file: {exc.code}") from exc
        session_string = data["session"]
        phone = phone or data["phone"]
    elif secrets_in.get("session_string"):
        session_string = secrets_in["session_string"]
    else:
        raise PermanentJobError("session_path or a pasted session string is required")

    label = params.get("label") or f"import-{phone[-4:]}"

    product = db.session.get(Product, product_id)
    if not product:
        raise PermanentJobError(f"product {product_id} not found")

    if not tgsvc.validate_session(session_string, current_app.config):
        raise PermanentJobError("invalid_session")

    item = delivery.add_tg_stock(product, label, phone, session_string, password_2fa, created_by)
    db.session.commit()
    if not session_path:
        # A pasted string exists nowhere else: write the encrypted backup file (setting-controlled,
        # best effort). An imported file already is the backup.
        delivery.store_session_backup(item, phone, session_string)
    return {"phone": phone[-4:]}


@handler("tg_handoff", queue="telegram", timeout=960, max_attempts=1,
         manual=False, permission="links.write")
def tg_handoff(params: dict[str, Any], job: Job) -> dict[str, Any] | None:
    """Code relay: relay Telegram's login code to the buyer's page while they log in on their device.

    Success (a new authorisation appeared): the stored session is purged and the link and the item
    become `delivered`. Timeout: nothing changes in the database — the item stays reserved with its
    session, so the buyer can press "Get code" again (a new job, see `public.start_handoff`).
    """
    from app.common import crypto
    from app.extensions import get_redis
    from app.models import StockItem
    from app.services import delivery
    from app.services import telegram as tgsvc

    link_id = int(params["link_id"])
    item_id = int(params["item_id"])

    link = db.session.get(DeliveryLink, link_id)
    if link is None or link.status not in delivery.HANDOFF_LINK_STATUSES:
        raise PermanentJobError("link_not_claimed")
    item = db.session.get(StockItem, item_id)
    if item is None or not item.payload_enc or link.stock_item_id != item.id:
        raise PermanentJobError(f"stock item {item_id} not found or purged")

    # The whole attempt (code wait + login confirmation) stays well inside the 960 s job timeout.
    window_s = delivery.handoff_timeout_min() * 60          # 180..900 s
    code_wait_s = min(300, window_s // 2)
    auth_poll_s = window_s - code_wait_s
    status_key, code_key = f"tg:status:{link_id}", f"tg:code:{link_id}"
    status_ttl = window_s + 300

    payload = json.loads(crypto.decrypt(item.payload_enc))
    session_string = str(payload["session_string"])  # only in memory, never logged
    del payload
    db.session.commit()  # no transaction stays open during the long wait

    r = get_redis()
    r.setex(status_key, status_ttl, "listening")

    def _on_code(code: str) -> None:
        r.setex(code_key, auth_poll_s + 60, code)
        r.setex(status_key, status_ttl, "code_shown")

    try:
        login_detected = tgsvc.run_handoff_flow(session_string, current_app.config, on_code=_on_code,
                                                code_wait_s=code_wait_s, auth_poll_s=auth_poll_s)
    except Exception:
        # Telegram unreachable or the session broke: let the buyer's page offer "Get code" again
        # instead of showing "listening" until the Redis key expires. Nothing in the DB changed.
        r.delete(code_key)
        r.setex(status_key, 3600, "timeout")
        raise
    finally:
        del session_string
    r.delete(code_key)

    if not login_detected:
        r.setex(status_key, 3600, "timeout")
        audit.record("link.handoff_timeout", "delivery_link", link_id, {"job_id": job.id}, actor_label="system")
        db.session.commit()
        return {"delivered": False}

    current = now()
    db.session.execute(
        db.update(StockItem).where(StockItem.id == item_id)
        .values(payload_enc="", status="delivered", delivered_at=current, purge_after=current)
        .execution_options(synchronize_session=False))
    db.session.execute(
        db.update(DeliveryLink)
        .where(DeliveryLink.id == link_id, DeliveryLink.status.in_(delivery.HANDOFF_LINK_STATUSES))
        .values(status="delivered", delivered_at=current).execution_options(synchronize_session=False))
    audit.record("link.delivered", "delivery_link", link_id, {"product_id": link.product_id, "via": "code_relay"},
                 actor_label="system")
    db.session.commit()
    r.setex(status_key, 3600, "delivered")
    return {"delivered": True}


@handler("tg_cleanup", queue="telegram", timeout=60, max_attempts=2,
         manual=False, permission="stock.write")
def tg_cleanup(params: dict[str, Any], job: Job) -> dict[str, Any] | None:
    from app.common import crypto
    from app.extensions import db
    from app.models import StockItem
    from app.services import telegram as tgsvc

    item_id = params["item_id"]
    item = db.session.get(StockItem, item_id)
    if not item or not item.payload_enc:
        return None

    payload = json.loads(crypto.decrypt(item.payload_enc))
    session_string = payload.get("session_string", "")
    if session_string:
        tgsvc.cleanup_session(session_string, current_app.config)

    item.status = "disabled"
    db.session.commit()
    return {"item_id": item_id}
