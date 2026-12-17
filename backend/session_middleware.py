"""Give each browser its own chat session through a cookie.

The first response sets a random, HttpOnly cookie; every later request from that
browser (fetches, downloads, links) sends it back, and the request runs with
that session active (backend/core.py). Tabs of one browser share a session.

SameSite=Lax keeps other websites from sending the cookie with their POSTs, so
a malicious page cannot answer YES to a pending plan on the user's behalf.
"""

import os
import re
import secrets
from http.cookies import SimpleCookie

from backend import core

COOKIE_NAME = "chat_session"
COOKIE_MAX_AGE = 30 * 24 * 3600
_VALID_ID = re.compile(r"^[A-Za-z0-9_-]{32,64}$")


def _cookie_session_id(scope):
    for name, value in scope.get("headers", []):
        if name == b"cookie":
            cookie = SimpleCookie()
            try:
                cookie.load(value.decode("latin-1"))
            except Exception:
                continue
            morsel = cookie.get(COOKIE_NAME)
            if morsel and _VALID_ID.match(morsel.value):
                return morsel.value
    return None


def _is_https(scope):
    if scope.get("scheme") == "https":
        return True
    for name, value in scope.get("headers", []):
        if name == b"x-forwarded-proto":
            return value.decode("latin-1").split(",")[0].strip().lower() == "https"
    return os.getenv("SESSION_COOKIE_SECURE", "").strip().lower() in {"1", "true", "yes"}


class SessionMiddleware:
    """Pure ASGI middleware, so the session also covers streamed responses."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        session_id = _cookie_session_id(scope)
        new_cookie = None
        if session_id is None:
            session_id = secrets.token_urlsafe(32)
            attributes = [f"{COOKIE_NAME}={session_id}", "Path=/", f"Max-Age={COOKIE_MAX_AGE}",
                          "HttpOnly", "SameSite=Lax"]
            if _is_https(scope):
                attributes.append("Secure")
            new_cookie = "; ".join(attributes).encode("latin-1")

        async def send_with_cookie(message):
            if new_cookie and message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + [(b"set-cookie", new_cookie)]
            await send(message)

        token = core.activate_session(session_id)
        try:
            await self.app(scope, receive, send_with_cookie)
        finally:
            core.deactivate_session(token)
