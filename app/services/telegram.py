"""Telethon operations for Telegram account delivery (Stage D — ADR-011).

Security invariants:
- Session strings are only held in memory; they are never logged, returned in API responses
  or written to files.
- OTP codes never reach the database; they live only in Redis with a TTL.
- Phone numbers are never logged (use last-4-digits masks in log messages where needed).

Delivery has two modes (ADR-011):
  1. Session file download (`prepare_session_for_download`): revokes other sessions, returns JSON dict
     for the buyer to download.
  2. Code relay (`run_handoff_flow`): listens for 777000 messages while buyer triggers a login from
     their device; detects the new authorisation and signals completion.

Acquiring an account (`run_login_flow`) keeps **one** TelegramClient alive for the whole login:
Telegram binds a login code to the session that requested it, so the code request, the sign-in and
the 2FA step must all run on the same client.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)
_CODE_RE = re.compile(r"\b(\d{5,6})\b")

# One login attempt holds a worker slot while it waits for the operator (dedicated `telegram` queue).
MAX_CODE_ATTEMPTS = 3
CODE_WAIT_S = 300
PASSWORD_WAIT_S = 300

OnStage = Callable[..., None]
WaitInput = Callable[[str, int], str | None]


class LoginFailed(Exception):
    """A login that cannot continue. `code` is a stable identifier, never a Telegram message.

    It is safe to show in the panel and to store in a job error: it never carries a phone number,
    a login code, a 2FA password or a session string.
    """

    def __init__(self, code: str, **data: Any) -> None:
        super().__init__(code)
        self.code = code
        self.data = data


def _creds(cfg: dict) -> tuple[int, str]:
    return int(cfg["TELEGRAM_API_ID"]), cfg["TELEGRAM_API_HASH"]


def _delivery_channel(type_name: str) -> str:
    """Map Telethon's SentCodeType* class name to a short channel name for the operator."""
    for needle, name in (("App", "app"), ("Sms", "sms"), ("Call", "call"),
                         ("Flash", "call"), ("Email", "email")):
        if needle in type_name:
            return name
    return "other"


def run_login_flow(phone: str, cfg: dict, *, on_stage: OnStage, wait_input: WaitInput) -> str:
    """Log in interactively on a single client and return the StringSession string.

    on_stage(stage, **data)        — the caller persists progress (Redis state document).
    wait_input(kind, timeout)      — the caller fetches operator input ("code" / "password");
                                     returns None on timeout.

    Stages: sending_code → awaiting_code → signing_in → (awaiting_2fa → signing_in) → done.
    Raises LoginFailed with a safe code; never logs or returns the phone, code, password or session.
    """
    from telethon import TelegramClient
    from telethon.errors import (
        FloodWaitError,
        PhoneCodeExpiredError,
        PhoneCodeInvalidError,
        PhoneNumberBannedError,
        PhoneNumberUnoccupiedError,
        SessionPasswordNeededError,
    )
    from telethon.sessions import StringSession
    from telethon.tl.functions.auth import ResendCodeRequest

    api_id, api_hash = _creds(cfg)

    async def _run() -> str:
        client = TelegramClient(StringSession(), api_id, api_hash)
        await client.connect()
        try:
            on_stage("sending_code")
            try:
                sent = await client.send_code_request(phone)
            except FloodWaitError as exc:
                raise LoginFailed("flood_wait", seconds=int(getattr(exc, "seconds", 0) or 0)) from exc
            except PhoneNumberBannedError as exc:
                raise LoginFailed("phone_banned") from exc

            phone_code_hash = sent.phone_code_hash
            code_type = type(sent.type).__name__
            # Codes sent to an already-logged-in Telegram app are useless to us: force SMS.
            if "App" in code_type and getattr(sent, "next_type", None):
                try:
                    resent = await client(ResendCodeRequest(phone, phone_code_hash))
                except Exception:  # resend is best effort; fall back to the app code
                    log.info("telegram login: SMS resend refused, keeping the app code")
                else:
                    code_type = type(resent.type).__name__
                    phone_code_hash = resent.phone_code_hash
            delivery = _delivery_channel(code_type)

            attempt = 0
            while True:
                attempt += 1
                if attempt == 1:
                    on_stage("awaiting_code", delivery=delivery, attempts=0)
                code = await asyncio.to_thread(wait_input, "code", CODE_WAIT_S)
                if not code:
                    raise LoginFailed("code_timeout")
                on_stage("signing_in", delivery=delivery, attempts=attempt)
                try:
                    await client.sign_in(phone, code, phone_code_hash=phone_code_hash)
                except SessionPasswordNeededError as exc:
                    on_stage("awaiting_2fa", delivery=delivery)
                    password = await asyncio.to_thread(wait_input, "password", PASSWORD_WAIT_S)
                    if not password:
                        raise LoginFailed("password_timeout") from exc
                    on_stage("signing_in", delivery=delivery, attempts=attempt)
                    try:
                        await client.sign_in(password=password)
                    except Exception as pwd_exc:
                        raise LoginFailed("password_invalid") from pwd_exc
                    break
                except PhoneCodeInvalidError as exc:
                    # The old tool gave up here and the operator had to restart the whole login.
                    if attempt >= MAX_CODE_ATTEMPTS:
                        raise LoginFailed("code_invalid", attempts=attempt) from exc
                    on_stage("awaiting_code", delivery=delivery, error="code_invalid", attempts=attempt)
                    continue
                except PhoneCodeExpiredError as exc:
                    raise LoginFailed("code_expired") from exc
                except PhoneNumberUnoccupiedError as exc:
                    raise LoginFailed("phone_unoccupied") from exc
                except FloodWaitError as exc:
                    raise LoginFailed("flood_wait", seconds=int(getattr(exc, "seconds", 0) or 0)) from exc
                break

            return str(client.session.save())
        finally:
            with contextlib.suppress(Exception):
                await client.disconnect()

    return asyncio.run(_run())


def prepare_session_for_download(session_string: str, phone: str, cfg: dict) -> dict[str, Any]:
    """Connect the stored session, revoke all non-current authorisations, and return a dict
    suitable for the buyer's JSON download.  The result includes the session string; it must be
    written to the HTTP response and never stored in the DB or logs after this call.
    """
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.tl.functions.account import GetAuthorizationsRequest, ResetAuthorizationRequest

    api_id, api_hash = _creds(cfg)

    async def _run() -> dict[str, Any]:
        client = TelegramClient(StringSession(session_string), api_id, api_hash)
        await client.connect()
        try:
            me = await client.get_me()
            if me is None:
                raise RuntimeError("session_not_authorized")
            # Revoke all other authorizations
            auths = await client(GetAuthorizationsRequest())
            for auth in auths.authorizations:
                if not auth.current:
                    with contextlib.suppress(Exception):
                        await client(ResetAuthorizationRequest(hash=auth.hash))
            # Save the session string *after* revoking others
            session_saved = client.session.save()
            return {
                "phone": phone,
                "session": session_saved,
                "username": getattr(me, "username", "") or "",
                "first_name": getattr(me, "first_name", "") or "",
                "user_id": me.id,
                "api_id": api_id,
                "api_hash": api_hash,
            }
        finally:
            await client.disconnect()

    return asyncio.run(_run())


def run_handoff_flow(session_string: str, cfg: dict,
                     on_code: Callable[[str], None], *,
                     code_wait_s: int | None = None, auth_poll_s: int | None = None) -> bool:
    """Connect the stored session, listen for a login OTP from 777000 sent by the buyer
    triggering a login from their own device, detect the new authorisation and clean up.

    Args:
        session_string: Encrypted session, decrypted and held only in memory.
        cfg: Flask app config dict (TELEGRAM_API_ID, TELEGRAM_API_HASH).
        on_code: Callback invoked as soon as the OTP is intercepted; the caller writes
                 the code to Redis and sets tg:status = code_shown.
        code_wait_s: How long to wait for the login code (default 300 s).
        auth_poll_s: How long to wait, after the code, for the buyer's new authorisation
                     (default 600 s). The caller keeps the sum inside its job timeout.

    Returns:
        True if a new authorisation was detected (login succeeded), False on timeout.
        Only a success logs this session out; after a timeout the stored session stays valid,
        so the buyer can try again.
    """
    from telethon import TelegramClient, events
    from telethon.sessions import StringSession
    from telethon.tl.functions.account import GetAuthorizationsRequest
    from telethon.tl.functions.messages import DeleteHistoryRequest

    api_id, api_hash = _creds(cfg)
    code_wait = 300 if code_wait_s is None else max(int(code_wait_s), 1)
    auth_poll = 600 if auth_poll_s is None else max(int(auth_poll_s), 1)
    auth_interval_s = 6

    async def _run() -> bool:
        client = TelegramClient(StringSession(session_string), api_id, api_hash)
        await client.connect()
        login_detected = False
        try:
            me = await client.get_me()
            if me is None:
                return False

            # Baseline: last message id in 777000 before we start listening
            baseline_id = 0
            try:
                msgs = await client.get_messages(777000, limit=1)
                if msgs:
                    baseline_id = msgs[0].id
            except Exception:  # noqa: S110
                pass

            # Baseline authorization count
            auths_before = await client(GetAuthorizationsRequest())
            initial_count = len(auths_before.authorizations)

            # Code interceptor
            code_found: list[str] = []

            @client.on(events.NewMessage(from_users=777000))
            async def _on_code(event: Any) -> None:
                if event.id <= baseline_id:
                    return
                text = event.raw_text or ""
                m = _CODE_RE.search(text)
                if m and not code_found:
                    code_found.append(m.group(1))

            # Also check the 5 most recent messages right now (might have arrived already)
            try:
                recent = await client.get_messages(777000, limit=5)
                for msg in recent:
                    if msg.id > baseline_id:
                        text = msg.raw_text or ""
                        m = _CODE_RE.search(text)
                        if m and not code_found:
                            code_found.append(m.group(1))
            except Exception:  # noqa: S110
                pass

            # Wait up to code_wait_s for the code
            waited = 0
            while waited < code_wait and not code_found:
                await asyncio.sleep(1)
                waited += 1

            if not code_found:
                return False  # No code intercepted

            on_code(code_found[0])  # callback: writes to Redis, sets code_shown

            # Poll authorizations for up to auth_poll seconds to detect the buyer's new session
            polls = 0
            while polls * auth_interval_s < auth_poll:
                await asyncio.sleep(auth_interval_s)
                polls += 1
                try:
                    auths_now = await client(GetAuthorizationsRequest())
                    if len(auths_now.authorizations) > initial_count:
                        login_detected = True
                        break
                except Exception:  # noqa: S110
                    pass

        finally:
            # Clean up: delete the 777000 history (best effort). Log this session out only after
            # a successful handoff; on a timeout it must stay valid for the buyer's next attempt.
            with contextlib.suppress(Exception):
                await client(DeleteHistoryRequest(peer=777000, max_id=0))
            if login_detected:
                with contextlib.suppress(Exception):
                    await client.log_out()
            await client.disconnect()

        return login_detected

    try:
        return asyncio.run(_run())
    except Exception:
        log.warning("run_handoff_flow failed (non-fatal)")
        return False


def cleanup_session(session_string: str, cfg: dict) -> None:
    """Terminate all active sessions for the account."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    api_id, api_hash = _creds(cfg)

    async def _run() -> None:
        client = TelegramClient(StringSession(session_string), api_id, api_hash)
        await client.connect()
        try:
            await client.log_out()
        except Exception:  # noqa: S110 — log_out can fail on already-invalid sessions
            pass
        finally:
            await client.disconnect()

    try:
        asyncio.run(_run())
    except Exception:
        log.warning("cleanup_session failed (non-fatal)")


def validate_session(session_string: str, cfg: dict) -> bool:
    """Return True if session is valid and account is accessible."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    api_id, api_hash = _creds(cfg)

    async def _run() -> bool:
        try:
            client = TelegramClient(StringSession(session_string), api_id, api_hash)
            await client.connect()
            try:
                me = await client.get_me()
                return me is not None
            finally:
                await client.disconnect()
        except Exception:
            return False

    return asyncio.run(_run())
