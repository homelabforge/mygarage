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


def is_bare_address(value: str) -> bool:
    """True when the value has no padding and no angle bracket anywhere.

    The normalizer would read ``Name <addr>`` or a padded address as plain
    ``addr``, so anything that isn't bare shouldn't be matched against an account.
    """
    return value == value.strip() and "<" not in value and ">" not in value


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
