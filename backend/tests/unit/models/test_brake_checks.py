"""The brake CHECKs take exactly the vocabularies the API takes.

Import and the routes check values against the Literals in `wheel_layouts`, so
a Literal that grew without its CHECK (or its column width, on PostgreSQL)
would 500 the write instead of failing here. No database needed.
"""

import re
from typing import get_args

import pytest
from sqlalchemy import CheckConstraint, String, Table

import app.models.brake  # noqa: F401 (registers the brake tables on Base.metadata)
from app.constants.wheel_layouts import Axle, AxleBrakeType, BrakePosition, BrakeType
from app.database import Base

pytestmark = pytest.mark.unit


def _table(name: str) -> Table:
    return Base.metadata.tables[name]


def _in_list(table: str, check: str) -> list[str]:
    """The quoted values in the IN-list of the CHECK called `check` on `table`."""
    checks = {
        c.name: str(c.sqltext) for c in _table(table).constraints if isinstance(c, CheckConstraint)
    }
    return re.findall(r"'([^']*)'", checks[check])


@pytest.mark.parametrize(
    ("table", "column", "check", "vocabulary"),
    [
        ("brake_axles", "axle", "check_brake_axles_axle", get_args(Axle)),
        ("brake_axles", "brake_type", "check_brake_axles_brake_type", get_args(AxleBrakeType)),
        ("brake_jobs", "position", "check_brake_jobs_position", get_args(BrakePosition)),
        (
            "brake_measurements",
            "position",
            "check_brake_measurements_position",
            get_args(BrakePosition),
        ),
        (
            "brake_reminder_marks",
            "position",
            "check_brake_reminder_marks_position",
            get_args(BrakePosition),
        ),
    ],
    ids=["axle", "axle-type", "job-position", "measurement-position", "mark-position"],
)
def test_check_takes_the_vocabulary(
    table: str, column: str, check: str, vocabulary: tuple[str, ...]
) -> None:
    assert sorted(_in_list(table, check)) == sorted(vocabulary)
    column_type = _table(table).c[column].type
    assert isinstance(column_type, String) and column_type.length is not None
    assert column_type.length >= max(len(value) for value in vocabulary)


def test_brake_jobs_never_take_no_brakes() -> None:
    # A job is always on braked corners, so none stays an axle's alone.
    taken = sorted(_in_list("brake_jobs", "check_brake_jobs_brake_type"))
    assert taken == sorted(get_args(BrakeType))
    assert "none" not in taken
