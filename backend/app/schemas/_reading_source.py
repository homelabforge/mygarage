"""A reading's ``source`` as the responses read it.

Both ``source`` columns default to ``'manual'``. On migrated installs they were
never made NOT NULL, so a row can still hold an explicit NULL. A bare ``str``
would 500 that read.
"""

from typing import Any

from pydantic import field_validator


def _null_is_manual(value: object) -> object:
    return "manual" if value is None else value


def null_source_is_manual() -> Any:
    """Read a NULL ``source`` as ``"manual"``. Assign the result to a class attribute:

    _null_source_is_manual = null_source_is_manual()
    """
    return field_validator("source", mode="before")(_null_is_manual)
