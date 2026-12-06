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


def _creds(cfg: dict) -> tuple[int, str]:
    return int(cfg["TELEGRAM_API_ID"]), cfg["TELEGRAM_API_HASH"]


def request_code(phone: str, cfg: dict) -> str:
    """Send a code request to Telegram; return phone_code_hash (used for account acquisition)."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    api_id, api_hash = _creds(cfg)

    async def _run() -> str:
        client = TelegramClient(StringSession(), api_id, api_hash)
        await client.connect()
        try:
            result = await client.send_code_request(phone)
            return result.phone_code_hash
        finally:
            await client.disconnect()

    return asyncio.run(_run())


def start_session(phone: str, code: str, phone_code_hash: str,
                  password: str | None, cfg: dict) -> str:
    """Login and return a StringSession string. Never log the result."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    api_id, api_hash = _creds(cfg)

    async def _run() -> str:
        client = TelegramClient(StringSession(), api_id, api_hash)
        await client.connect()
        try:
            await client.sign_in(phone, code, phone_code_hash=phone_code_hash, password=password)
            return client.session.save()
        finally:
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
                     on_code: Callable[[str], None]) -> bool:
    """Connect the stored session, listen for a login OTP from 777000 sent by the buyer
    triggering a login from their own device, detect the new authorisation and clean up.

    Args:
        session_string: Encrypted session, decrypted and held only in memory.
        cfg: Flask app config dict (TELEGRAM_API_ID, TELEGRAM_API_HASH).
        on_code: Callback invoked as soon as the OTP is intercepted; the caller writes
                 the code to Redis and sets tg:status = code_shown.

    Returns:
        True if a new authorisation was detected (login succeeded), False on timeout.
    """
    from telethon import TelegramClient, events
    from telethon.sessions import StringSession
    from telethon.tl.functions.account import GetAuthorizationsRequest
    from telethon.tl.functions.messages import DeleteHistoryRequest

    api_id, api_hash = _creds(cfg)
    code_wait_s = 300
    auth_poll_s = 600
    auth_interval_s = 6

    async def _run() -> bool:
        client = TelegramClient(StringSession(session_string), api_id, api_hash)
        await client.connect()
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
            while waited < code_wait_s and not code_found:
                await asyncio.sleep(1)
                waited += 1

            if not code_found:
                return False  # No code intercepted

            on_code(code_found[0])  # callback: writes to Redis, sets code_shown

            # Poll authorizations for up to auth_poll_s to detect the buyer's new session
            login_detected = False
            polls = 0
            while polls * auth_interval_s < auth_poll_s:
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
            # Clean up: delete 777000 history (best-effort), log out this session
            with contextlib.suppress(Exception):
                await client(DeleteHistoryRequest(peer=777000, max_id=0))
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
