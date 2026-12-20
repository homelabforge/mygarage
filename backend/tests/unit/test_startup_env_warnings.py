"""Removed JWT environment variables are named at startup without their values."""

import logging

import pytest

from app.main import warn_removed_auth_env_vars

_REMOVED = (
    "MYGARAGE_SECRET_KEY",
    "MYGARAGE_ACCESS_TOKEN_EXPIRE_MINUTES",
    "MYGARAGE_JWT_COOKIE_SAMESITE",
)


def test_each_removed_variable_warns_once_without_printing_its_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for name in _REMOVED:
        monkeypatch.setenv(name, "operator-secret-value")

    with caplog.at_level(logging.WARNING, logger="app.main"):
        warn_removed_auth_env_vars()

    messages = [record.getMessage() for record in caplog.records]
    for name in _REMOVED:
        assert sum(name in message for message in messages) == 1
    assert "operator-secret-value" not in caplog.text


def test_unset_variables_log_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for name in _REMOVED:
        monkeypatch.delenv(name, raising=False)

    with caplog.at_level(logging.WARNING, logger="app.main"):
        warn_removed_auth_env_vars()

    assert caplog.records == []
