"""Unit tests for the one email normalizer (utils/emails.py).

``normalize_email`` lowercases the domain the way EmailStr does, so two
account emails that differ only in domain case come out the same.
``is_bare_address`` flags the spellings it would fold onto some other
address: padded or bracketed ones, and lookalikes like a fullwidth domain,
a dot lookalike, a Kelvin sign or a decomposed local part.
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
        # Greek capital KOS: each sigma lowercases to the plain one, never the final one.
        ("x@\u039a\u039f\u03a3-1.gr", "x@\u03ba\u03bf\u03c3-1.gr"),
        ("x@\u03ba\u03bf\u03c2-1.gr", "x@\u03ba\u03bf\u03c2-1.gr"),  # a final sigma stays one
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
        # Non-ASCII may only change by case in the same script, plus an ASCII role name.
        ("victim@ｅｘａｍｐｌｅ.com", False),  # fullwidth, remapped to example.com
        ("victim@example。com", False),  # ideographic full stop, remapped to a dot
        ("victim@ＥＸＡＭＰＬＥ.ＣＯＭ", False),
        ("x@bücher.de", True),
        ("Bob@Bücher.DE", True),  # only ASCII changes
        ("x@BÜCHER.de", True),  # case in the same script
        ("admin@İNTRANET", True),  # the validator refuses it, and the fallback is ASCII-only
        ("x@XN--BCHER-KVA.de", True),  # ASCII passes as it is
        ("Support@bücher.de", True),  # the validator lowercases RFC 2142 role names
        ("SUPPORT@Bücher.DE", True),
        ("vic\u0301tim@bücher.de", False),  # decomposed, the validator composes it
        ("mar\u212aeting@example.com", False),  # Kelvin sign becomes K, then the role name lowers
        ("mar\u212aeting@bücher.de", False),
        ("x@example.\u212aom", False),  # Kelvin sign in the domain lowercases to k
        ("x@İstanbul.com", False),  # İ lowercases to i plus a combining dot
        # A punycode label beside a non-ASCII one decodes, in either case.
        ("\u00f1@xn--bcher-kva.de", True),
        ("\u00f1@XN--BCHER-KVA.de", True),
        ("x@xn--bcher-kva.\u4e2d\u56fd", True),
        ("x@XN--BCHER-KVA.\u4e2d\u56fd", True),
        ("\u00f1@example\uff0ecom", False),  # fullwidth full stop, remapped to a dot
        ("\u00f1@example\uff61com", False),  # halfwidth ideographic full stop
        # Greek capitals KOS lowercase letter by letter, so the sigma isn't the final one.
        ("x@\u039a\u039f\u03a3-1.gr", True),
        ("x@\u03ba\u03bf\u03c2-1.gr", True),
    ],
)
def test_is_bare_address(value: str, bare: bool) -> None:
    """Padding, an angle bracket, or a lookalike the normalizer would fold onto plain letters."""
    assert is_bare_address(value) is bare
