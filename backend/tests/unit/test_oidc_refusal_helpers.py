"""The SSO tests' cookie reader reads a repeated session cookie the way a browser does."""

from httpx import Response

from app.config import settings
from tests.integration._oidc_refusals import session_cookie_max_age


def _set_cookies(*cookies: str) -> Response:
    return Response(200, headers=[("set-cookie", cookie) for cookie in cookies])


def test_a_later_session_cookie_without_max_age_has_none() -> None:
    # The browser keeps the last one, so the first one's Max-Age doesn't carry over.
    name = settings.session_cookie_name
    response = _set_cookies(f"{name}=first; Max-Age=600; Path=/", f"{name}=second; Path=/")

    assert session_cookie_max_age(response) is None


def test_the_last_session_cookie_gives_the_max_age() -> None:
    name = settings.session_cookie_name
    response = _set_cookies(
        f"{name}=first; Path=/",
        f"{name}=second; Max-Age=600; Path=/",
        "other_cookie=x; Max-Age=5",
    )

    assert session_cookie_max_age(response) == 600
