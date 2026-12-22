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


def _lower_each(text: str) -> str:
    """Lowercase one character at a time, the way the validator maps case.

    ``str.lower()`` turns a sigma at the end of a word final, and the validator doesn't.
    """
    return "".join(ch.lower() for ch in text)


def _label_ok(raw: str, normalized: str) -> bool:
    """True when the validator only changed this domain label's case, or decoded its A-label."""
    if raw.isascii():
        # No A-label decodes to ASCII, so a decoded one can't pass for another plain name.
        return normalized == raw.lower() or raw.lower().startswith("xn--")
    # The first is the validator's refusal fallback, the second its own lowercasing.
    return normalized == raw.translate(_ASCII_LOWER) or (
        normalized == _lower_each(raw) and not _lowers_into_ascii(raw)
    )


def is_bare_address(value: str) -> bool:
    """True when the value isn't padded or bracketed and can't fold onto another address.

    ASCII passes, since case and punycode aren't lookalikes. In a non-ASCII value
    each domain label may only change by case in the same script, or decode from
    an A-label, so a fullwidth domain, a dot lookalike or a Kelvin sign can't
    pass for plain letters.
    """
    if value != value.strip() or "<" in value or ">" in value:
        return False
    if value.isascii():
        return True
    raw_local, _, raw_domain = value.rpartition("@")
    local, _, domain = normalize_email(value).rpartition("@")
    raw_labels, labels = raw_domain.split("."), domain.split(".")
    # A dot lookalike becomes a real dot, so it adds a label.
    if len(raw_labels) != len(labels):
        return False
    domain_ok = all(_label_ok(raw, norm) for raw, norm in zip(raw_labels, labels))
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
