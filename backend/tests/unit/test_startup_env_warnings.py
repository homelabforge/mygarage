"""Removed JWT environment variables are named at startup without their values."""

import logging
from pathlib import Path
from typing import NoReturn

import pytest
from starlette.testclient import TestClient

from app import main as app_main
from app.config import settings
from app.main import warn_removed_auth_env_vars
from app.routes import backup as backup_routes

_REMOVED = (
    "MYGARAGE_SECRET_KEY",
    "MYGARAGE_ACCESS_TOKEN_EXPIRE_MINUTES",
    "MYGARAGE_JWT_COOKIE_SAMESITE",
    "MYGARAGE_ALGORITHM",
    "MYGARAGE_JWT_COOKIE_NAME",
    "MYGARAGE_JWT_COOKIE_HTTPONLY",
)


class _StopStartupError(Exception):
    """Raised in place of the backup service, so startup ends there."""


def _set_all_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set every removed variable to a value that must never reach the log."""
    for name in _REMOVED:
        monkeypatch.setenv(name, "operator-secret-value")


def _assert_each_named_once(caplog: pytest.LogCaptureFixture) -> None:
    """Each removed variable shows up in exactly one warning, and its value in none."""
    messages = [record.getMessage() for record in caplog.records]
    for name in _REMOVED:
        assert sum(name in message for message in messages) == 1
    assert "operator-secret-value" not in caplog.text


def test_each_removed_variable_warns_once_without_printing_its_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _set_all_removed(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="app.main"):
        warn_removed_auth_env_vars()

    _assert_each_named_once(caplog)


def test_startup_warns_about_every_removed_variable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _set_all_removed(monkeypatch)
    monkeypatch.setattr(settings, "data_dir", tmp_path)

    def _stop() -> NoReturn:  # stop before the restore check and the database
        raise _StopStartupError

    monkeypatch.setattr(backup_routes, "get_backup_service", _stop)

    with caplog.at_level(logging.WARNING, logger="app.main"):
        with pytest.raises(_StopStartupError):
            with TestClient(app_main.app):
                pass

    _assert_each_named_once(caplog)


def test_unset_variables_log_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for name in _REMOVED:
        monkeypatch.delenv(name, raising=False)

    with caplog.at_level(logging.WARNING, logger="app.main"):
        warn_removed_auth_env_vars()

    assert caplog.records == []
