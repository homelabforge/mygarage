"""One normalizer for account emails.

It gives back what EmailStr would, domain lowercased, so two addresses that
only differ there come out the same. Values the validator refuses get an
ASCII-only fallback. ``is_bare_address`` spots the spellings it would quietly
turn into some other address.
"""

import string

from pydantic import validate_email
from pydantic_core import PydanticCustomError

_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _lowers_into_ascii(text: str) -> bool:
    """True when a non-ASCII character lowercases into ASCII, like the Kelvin sign or İ."""
    return any(c.isascii() for ch in text if not ch.isascii() for c in ch.lower())


def is_bare_address(value: str) -> bool:
    """True when the value isn't padded or bracketed and can't fold onto another address.

    ASCII passes, since case and punycode aren't lookalikes. A non-ASCII value may
    only change by case in the same script, so a fullwidth domain or a Kelvin sign
    can't pass for plain letters.
    """
    if value != value.strip() or "<" in value or ">" in value:
        return False
    if value.isascii():
        return True
    raw_local, _, raw_domain = value.rpartition("@")
    local, _, domain = normalize_email(value).rpartition("@")
    # The first is the validator's refusal fallback, the second its own lowercasing.
    domain_ok = domain == raw_domain.translate(_ASCII_LOWER) or (
        domain == raw_domain.lower() and not _lowers_into_ascii(raw_domain)
    )
    # Only an ASCII role name like Support gets lowercased.
    local_ok = local == raw_local or (raw_local.isascii() and local == raw_local.lower())
    return domain_ok and local_ok


def normalize_email(value: str) -> str:
    """Normalize an email the way EmailStr does.

    The validator refuses some real addresses, like an IdP's admin@LOCALHOST.
    For those we strip the whitespace and lowercase only the ASCII letters after
    the last @, so nothing else changes the length.
    """
    try:
        return validate_email(value)[1]
    except PydanticCustomError:
        pass
    stripped = value.strip()
    local, at, domain = stripped.rpartition("@")
    if not at:
        return stripped
    return f"{local}@{domain.translate(_ASCII_LOWER)}"
