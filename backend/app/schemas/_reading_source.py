"""A reading's ``source`` as the responses read it.

``odometer_records.source`` and ``hours_records.source`` are nullable on
installs migrated from before the column had a default, and a NULL there was
always a hand entry. A bare ``str`` would 500 the read instead.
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
