"""One normalizer for account emails.

It gives back what EmailStr would, domain lowercased, so two addresses that
only differ there come out the same. Values the validator refuses get an
ASCII-only fallback.
"""

import string

from pydantic import validate_email
from pydantic_core import PydanticCustomError

_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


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
