"""Unit tests for Settings configuration and session-cookie transport."""

from datetime import timedelta

import pytest
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import Response


class TestSettingsDefaults:
    """Test default Settings values."""

    def test_default_session_lifetimes(self):
        """The browser defaults are 30 days idle and 90 days absolute."""
        from app.config import Settings

        s = Settings()
        assert s.session_idle_timeout_minutes == 30 * 24 * 60
        assert s.session_absolute_timeout_days == 90
        assert s.session_cookie_name == "mygarage_session"

    def test_removed_jwt_settings_are_gone(self):
        """Bearer tokens are gone, so nothing should still configure their lifetime."""
        from app.config import Settings

        fields = set(Settings.model_fields)
        for legacy in (
            "secret_key",
            "access_token_expire_minutes",
            "jwt_cookie_name",
            "jwt_cookie_max_age",
            "jwt_cookie_samesite",
        ):
            assert legacy not in fields


class TestSettingsEnvOverride:
    """Test environment variable overrides on fresh Settings instances."""

    def test_session_idle_timeout_env_override(self, monkeypatch):
        """Test MYGARAGE_SESSION_IDLE_TIMEOUT_MINUTES overrides default."""
        monkeypatch.setenv("MYGARAGE_SESSION_IDLE_TIMEOUT_MINUTES", "30")

        from app.config import Settings

        assert Settings().session_idle_timeout_minutes == 30

    def test_session_absolute_timeout_env_override(self, monkeypatch):
        """Test MYGARAGE_SESSION_ABSOLUTE_TIMEOUT_DAYS overrides default."""
        monkeypatch.setenv("MYGARAGE_SESSION_IDLE_TIMEOUT_MINUTES", "60")
        monkeypatch.setenv("MYGARAGE_SESSION_ABSOLUTE_TIMEOUT_DAYS", "7")

        from app.config import Settings

        assert Settings().session_absolute_timeout_days == 7

    def test_session_cookie_name_env_override(self, monkeypatch):
        """The cookie name is operator-configurable."""
        monkeypatch.setenv("MYGARAGE_SESSION_COOKIE_NAME", "custom_session")

        from app.config import Settings

        assert Settings().session_cookie_name == "custom_session"

    def test_idle_timeout_cannot_exceed_absolute_timeout(self, monkeypatch):
        """An idle allowance past the hard maximum is refused at startup."""
        monkeypatch.setenv("MYGARAGE_SESSION_IDLE_TIMEOUT_MINUTES", str(8 * 24 * 60))
        monkeypatch.setenv("MYGARAGE_SESSION_ABSOLUTE_TIMEOUT_DAYS", "7")

        from app.config import Settings

        with pytest.raises(ValidationError, match="session idle timeout"):
            Settings()


class TestSessionExpiry:
    """Session validity derives from the stored timestamps and the current settings."""

    def test_absolute_expiry_uses_configured_days(self, monkeypatch):
        from app.config import Settings
        from app.models.auth_session import AuthSession
        from app.services import auth_sessions
        from app.utils.datetime_utils import utc_now

        monkeypatch.setattr(
            auth_sessions,
            "settings",
            Settings(session_idle_timeout_minutes=60, session_absolute_timeout_days=7),
        )
        created = utc_now()
        session = AuthSession(created_at=created, last_seen_at=created)

        assert auth_sessions.session_absolute_expiry(session) == created + timedelta(days=7)

    def test_idle_and_absolute_limits_both_bound_validity(self, monkeypatch):
        from app.config import Settings
        from app.models.auth_session import AuthSession
        from app.services import auth_sessions
        from app.utils.datetime_utils import utc_now

        monkeypatch.setattr(
            auth_sessions,
            "settings",
            Settings(session_idle_timeout_minutes=60, session_absolute_timeout_days=7),
        )
        now = utc_now()

        idle = AuthSession(
            created_at=now - timedelta(days=1), last_seen_at=now - timedelta(minutes=61)
        )
        old = AuthSession(
            created_at=now - timedelta(days=8), last_seen_at=now - timedelta(minutes=1)
        )
        live = AuthSession(
            created_at=now - timedelta(days=1), last_seen_at=now - timedelta(minutes=1)
        )

        assert auth_sessions.session_is_valid(idle, now) is False
        assert auth_sessions.session_is_valid(old, now) is False
        assert auth_sessions.session_is_valid(live, now) is True


def _request(scheme: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "scheme": scheme,
            "server": ("test", 80),
            "client": ("127.0.0.1", 12345),
            "headers": [],
            "query_string": b"",
            "root_path": "",
        }
    )


def _set_cookie(
    monkeypatch: pytest.MonkeyPatch, scheme: str, *, auth_method: str = "local"
) -> str:
    from app.config import settings
    from app.utils.auth_cookies import set_session_cookie

    monkeypatch.delenv("MYGARAGE_SESSION_COOKIE_SECURE", raising=False)
    monkeypatch.delenv("JWT_COOKIE_SECURE", raising=False)
    response = Response()
    set_session_cookie(
        response, _request(scheme), "session-token", auth_method=auth_method
    )
    assert settings.session_cookie_name in response.headers["set-cookie"]
    return response.headers["set-cookie"].lower()


class TestSessionCookieTransport:
    """The browser cookie is HttpOnly, Lax, and lives to the absolute limit."""

    def test_session_cookie_is_httponly_lax_and_absolute(self, monkeypatch):
        from app.config import settings

        header = _set_cookie(monkeypatch, "http")

        assert "httponly" in header
        assert "samesite=lax" in header
        assert f"max-age={settings.session_absolute_timeout_days * 86400}" in header

    def test_an_sso_session_cookie_is_capped_at_seven_days(self, monkeypatch):
        header = _set_cookie(monkeypatch, "http", auth_method="oidc")

        assert "httponly" in header
        assert f"max-age={7 * 86400}" in header

    def test_http_cookie_is_not_secure(self, monkeypatch):
        assert "; secure" not in _set_cookie(monkeypatch, "http")

    def test_https_cookie_is_secure(self, monkeypatch):
        assert "; secure" in _set_cookie(monkeypatch, "https")

    def test_clear_session_cookie_expires_it(self, monkeypatch):
        from app.config import settings
        from app.utils.auth_cookies import clear_session_cookie

        monkeypatch.delenv("MYGARAGE_SESSION_COOKIE_SECURE", raising=False)
        monkeypatch.delenv("JWT_COOKIE_SECURE", raising=False)
        response = Response()
        clear_session_cookie(response, _request("http"))
        header = response.headers["set-cookie"].lower()

        assert settings.session_cookie_name in header
        assert "max-age=0" in header or "expires=" in header


class TestServiceLinkPort:
    """Regression tests for issue #102 — K8s/Docker service-link PORT collision."""

    def test_kubernetes_service_link_port_is_ignored(self, monkeypatch):
        """A K8s Service named 'mygarage' injects MYGARAGE_PORT=tcp://ip:port.

        That must not crash startup; the port falls back to the default.
        """
        monkeypatch.setenv("MYGARAGE_PORT", "tcp://10.104.104.172:8686")

        from app.config import Settings

        s = Settings()
        assert s.port == 8686  # default, not the tcp:// string

    def test_explicit_numeric_port_still_applies(self, monkeypatch):
        """A real integer MYGARAGE_PORT override is preserved."""
        monkeypatch.setenv("MYGARAGE_PORT", "9000")

        from app.config import Settings

        s = Settings()
        assert s.port == 9000

    def test_blank_port_falls_back_to_default(self, monkeypatch):
        """An empty MYGARAGE_PORT falls back to the default rather than erroring."""
        monkeypatch.setenv("MYGARAGE_PORT", "")

        from app.config import Settings

        s = Settings()
        assert s.port == 8686

    def test_default_port_when_unset(self):
        """Sanity: with no env var, the default port applies."""
        from app.config import Settings

        s = Settings()
        assert s.port == 8686
