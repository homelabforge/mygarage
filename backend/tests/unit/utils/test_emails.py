"""Unit tests for the one email normalizer (utils/emails.py).

``normalize_email`` lowercases the domain the way EmailStr does, so two
account emails that differ only in domain case come out the same.
``is_bare_address`` flags the padded and bracketed spellings it would fold.
"""

import pytest
from pydantic import EmailStr, TypeAdapter

from app.utils.emails import is_bare_address, normalize_email


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Bob@Example.COM", "Bob@example.com"),
        ("bob@EXAMPLE.co.uk", "bob@example.co.uk"),
        ("Bob@example.com", "Bob@example.com"),
        ("Support@EXAMPLE.COM", "support@example.com"),  # RFC 2142 role name, as EmailStr does
        ("x@XN--BCHER-KVA.de", "x@bücher.de"),
        (" bob@example.com ", "bob@example.com"),
        ("admin@LOCALHOST", "admin@localhost"),
        ("Admin@LocalHost", "Admin@localhost"),
        (" admin@LOCALHOST ", "admin@localhost"),  # fallback strips too
        ("admin@İNTRANET", "admin@İntranet"),  # fallback lowers ASCII only
        ("A@B@LOCALHOST", "A@B@localhost"),  # splits at the last @
        ("no-at-sign", "no-at-sign"),
        (" no-at-sign ", "no-at-sign"),
        ("", ""),
    ],
)
def test_normalize_email(raw: str, expected: str) -> None:
    assert normalize_email(raw) == expected
    assert normalize_email(expected) == expected


def test_fallback_keeps_the_length() -> None:
    raw = "admin@İNTRANET"
    assert len(normalize_email(raw)) == len(raw)


def test_normalize_email_matches_emailstr() -> None:
    adapter = TypeAdapter(EmailStr)
    for raw in (
        "Bob@Example.COM",
        "Support@EXAMPLE.COM",
        "x@XN--BCHER-KVA.de",
        "Bob <Bob@Example.com>",
    ):
        assert normalize_email(raw) == adapter.validate_python(raw)


@pytest.mark.parametrize(
    ("value", "bare"),
    [
        ("bob@example.com", True),
        ("Bob@EXAMPLE.COM", True),  # case is the normalizer's job, not this one's
        (" bob@example.com", False),
        ("bob@example.com ", False),
        ("\tbob@example.com\n", False),
        ("<bob@example.com", False),
        ("bob@example.com>", False),
        ("Bob <bob@example.com>", False),
        ('"Bob" <bob@example.com>', False),
        ("", True),  # nothing to pad or bracket; the SSO path calls it missing before this
    ],
)
def test_is_bare_address(value: str, bare: bool) -> None:
    """Padding or an angle bracket anywhere means it isn't a bare address."""
    assert is_bare_address(value) is bare
