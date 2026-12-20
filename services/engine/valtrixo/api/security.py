"""Bearer-token authorization and short-lived signed WebSocket tickets.

Roles: ``read`` (dashboard data), ``write`` (journal and risk settings) and ``admin`` (scanner control).
Each role includes the ones before it. Tokens are compared in constant time.
Browsers never hold the long-lived tokens: the Next.js server calls ``POST /api/auth/ws-ticket`` with
the read token and hands the browser a ticket that expires in ``API_WS_TICKET_TTL_SECONDS``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from enum import StrEnum

from valtrixo.core.config import Settings


class Role(StrEnum):
    READ = "read"
    WRITE = "write"
    ADMIN = "admin"


def _eq(a: str, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def role_for_token(token: str | None, settings: Settings) -> Role | None:
    """Role granted by a bearer token, or None. Higher roles include lower ones."""
    if token and _eq(token, settings.api_admin_token):
        return Role.ADMIN
    if token and _eq(token, settings.api_write_token):
        return Role.WRITE
    if token and _eq(token, settings.api_read_token):
        return Role.READ
    return None


def reads_are_open(settings: Settings) -> bool:
    """Only in development/test with no read token configured are read endpoints unauthenticated."""
    return settings.env != "production" and not settings.api_read_token


def writes_are_open(settings: Settings) -> bool:
    """Local development with no tokens at all: journal and risk settings are editable without auth."""
    return settings.env != "production" and not (
        settings.api_read_token or settings.api_write_token or settings.api_admin_token
    )


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def issue_ws_ticket(settings: Settings, role: Role, now: float | None = None) -> tuple[str, int]:
    if not settings.api_ws_ticket_secret:
        raise RuntimeError("API_WS_TICKET_SECRET is not configured")
    exp = int((now if now is not None else time.time()) + settings.api_ws_ticket_ttl_seconds)
    payload = _b64(json.dumps({"exp": exp, "role": role.value}, separators=(",", ":")).encode())
    sig = _b64(hmac.new(settings.api_ws_ticket_secret.encode(), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{sig}", exp


def verify_ws_ticket(ticket: str | None, settings: Settings, now: float | None = None) -> Role | None:
    if not ticket or not settings.api_ws_ticket_secret or "." not in ticket:
        return None
    payload, sig = ticket.rsplit(".", 1)
    expected = _b64(
        hmac.new(settings.api_ws_ticket_secret.encode(), payload.encode(), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        data = json.loads(_unb64(payload))
        exp = int(data["exp"])
        role = Role(data["role"])
    except (ValueError, KeyError, TypeError):
        return None
    if exp < (now if now is not None else time.time()):
        return None
    return role


def ws_open_without_ticket(settings: Settings) -> bool:
    return settings.env != "production" and not settings.api_ws_ticket_secret
