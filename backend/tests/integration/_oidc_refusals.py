"""What an SSO refusal says, the code it sends the login page, and the check for that redirect.

The sentences and codes are the tests' own copies, never imported from ``app``,
so a change to one in the app fails a test instead of quietly moving with it.
Only the cookie name, the absolute timeout and the SSO cap come from ``app``.
The first two are config, and ``test_auth_sessions.py`` pins the cap at seven
days on its own.
"""

from urllib.parse import parse_qs, urlsplit

from httpx import Response

from app.config import settings
from app.services.auth_sessions import SSO_SESSION_MAX_AGE

DISABLED = "User account is disabled"
EMAIL_LINKED_ELSEWHERE = (
    "This email belongs to an account that is linked to a different sign-in. "
    "Ask an administrator to allow an SSO relink for it."
)
EMAIL_NO_PASSWORD = (
    "An account with this email exists but has no password to confirm it. "
    "Ask an administrator to allow an SSO relink for it."
)
USERNAME_LINKED_ELSEWHERE = (
    "This username belongs to an account that is linked to a different sign-in. "
    "Ask an administrator to allow an SSO relink for it."
)
USERNAME_NO_PASSWORD = (
    "An account with this username exists but has no password to confirm it. "
    "Ask an administrator to allow an SSO relink for it."
)
NO_ACCOUNT = (
    "No MyGarage account matches this sign-in, and automatic account creation is off. "
    "Ask an administrator to create your account."
)
EMAIL_SHARED = (
    "More than one MyGarage account uses this email. Ask an administrator to sort them out."
)

# The code each refusal sends the login page, as the frontend matches it.
CODES: dict[str, str] = {
    DISABLED: "account_disabled",
    EMAIL_LINKED_ELSEWHERE: "email_linked_elsewhere",
    EMAIL_NO_PASSWORD: "email_no_password",
    USERNAME_LINKED_ELSEWHERE: "username_linked_elsewhere",
    USERNAME_NO_PASSWORD: "username_no_password",
    NO_ACCOUNT: "no_account",
    EMAIL_SHARED: "failed",
}

# Every code a refusal can send the login page.
REFUSAL_CODES: tuple[str, ...] = tuple(CODES.values())


def sets_auth_cookie(response: Response) -> bool:
    """Whether the response sets the session cookie."""
    return any(
        cookie.startswith(f"{settings.session_cookie_name}=")
        for cookie in response.headers.get_list("set-cookie")
    )


def session_cookie_max_age(response: Response) -> int | None:
    """The Max-Age on the session cookie the response sets, None when there isn't one.

    A browser keeps the last Set-Cookie for a name, so the last one wins here too.
    """
    max_age: int | None = None
    for cookie in response.headers.get_list("set-cookie"):
        name, _, rest = cookie.partition("=")
        if name != settings.session_cookie_name:
            continue
        max_age = None
        for attribute in rest.split(";")[1:]:
            key, _, value = attribute.strip().partition("=")
            if key.lower() == "max-age":
                max_age = int(value)
    return max_age


def assert_sso_cookie_capped(response: Response) -> None:
    """The session cookie lasts the SSO cap, not the longer absolute timeout."""
    cap = int(SSO_SESSION_MAX_AGE.total_seconds())
    assert settings.session_absolute_timeout_days * 86400 > cap  # the cap is what binds
    assert session_cookie_max_age(response) == cap


def assert_sent_to_login(response: Response, code: str) -> None:
    """A 302 to the login page carrying the code and nothing else, and no auth cookie."""
    assert response.status_code == 302, response.text
    location = urlsplit(response.headers["location"])
    assert location.path == "/login"
    assert parse_qs(location.query) == {"sso_error": [code]}
    assert not sets_auth_cookie(response)
