"""The test suite stays out of the real data directory.

The backup and attachment tests used to touch `/data` at import and skip when
it wasn't writable, which was everywhere they ran, so 20 tests skipped for
months. Where it was writable they wrote into the real `/data`. Point the code
at a tmp dir instead.
"""

from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parents[1]
THIS_FILE = Path(__file__).resolve()

# The probe's names, and the env lookup it was built on.
NEEDLES = ("HAS_WRITE_ACCESS", "requires_write_access", 'getenv("DATA_DIR"')


def test_no_test_module_probes_the_data_dir() -> None:
    hits = [
        f"{path.relative_to(TESTS_DIR)}: {needle}"
        for path in sorted(TESTS_DIR.rglob("*.py"))
        if path.resolve() != THIS_FILE
        for needle in NEEDLES
        if needle in path.read_text(encoding="utf-8")
    ]

    assert hits == []


def test_auth_sessions_need_no_jwt_signing_key_setting() -> None:
    """Browser auth is session-backed, so config no longer generates a signing key."""
    from app.config import Settings, settings

    assert "secret_key" not in Settings.model_fields
    assert not hasattr(settings, "secret_key")
    assert settings.session_cookie_name
