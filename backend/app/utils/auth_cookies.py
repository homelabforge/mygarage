"""Cookie transport for browser authentication.

Browser sessions are HttpOnly cookies whose random value is never visible to
JavaScript. The login challenge uses a separate short-lived cookie so that a
password step never touches an existing session.
"""

from __future__ import annotations

from fastapi import Request, Response

from app.config import settings
from app.services.auth_sessions import SSO_SESSION_MAX_AGE
from app.utils.request_scheme import get_cookie_secure

COOKIE_PATH = "/"

#: A password sign-in waiting for TOTP or enrollment.
LOGIN_CHALLENGE_COOKIE_NAME = "mygarage_login"
LOGIN_CHALLENGE_MAX_AGE = 10 * 60


def _set_cookie(response: Response, request: Request, key: str, value: str, max_age: int) -> None:
    response.set_cookie(
        key=key,
        value=value,
        max_age=max_age,
        httponly=True,
        secure=get_cookie_secure(request),
        samesite="lax",
        path=COOKIE_PATH,
    )


def _delete_cookie(response: Response, request: Request, key: str) -> None:
    response.delete_cookie(
        key=key,
        httponly=True,
        secure=get_cookie_secure(request),
        samesite="lax",
        path=COOKIE_PATH,
    )


def set_session_cookie(
    response: Response, request: Request, token: str, *, auth_method: str = "local"
) -> None:
    """Persist a completed sign-in until its hard maximum.

    Idle expiry is enforced by the server against the stored activity time, so
    the cookie itself need not be reissued on every request.
    """
    max_age = settings.session_absolute_timeout_days * 24 * 60 * 60
    if auth_method == "oidc":
        max_age = min(max_age, int(SSO_SESSION_MAX_AGE.total_seconds()))
    _set_cookie(
        response,
        request,
        settings.session_cookie_name,
        token,
        max_age,
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    """Remove the browser session cookie."""
    _delete_cookie(response, request, settings.session_cookie_name)


def set_login_challenge_cookie(response: Response, request: Request, token: str) -> None:
    """Set the short-lived challenge cookie for a half-finished sign-in."""
    _set_cookie(
        response,
        request,
        LOGIN_CHALLENGE_COOKIE_NAME,
        token,
        LOGIN_CHALLENGE_MAX_AGE,
    )


def clear_login_challenge_cookie(response: Response, request: Request) -> None:
    """Remove the challenge cookie, whether it succeeded, expired, or was abandoned."""
    _delete_cookie(response, request, LOGIN_CHALLENGE_COOKIE_NAME)


def read_login_challenge_cookie(request: Request) -> str | None:
    """The raw login challenge token from this request, if any."""
    return request.cookies.get(LOGIN_CHALLENGE_COOKIE_NAME)
