"""A lined JSON row takes its fuels' label, so the importer never relabels it (#344, R1-F2).

Pure: the row builder runs with no database. A recorder stands in for the
relabel so the test sees whether it ran, not just what it returned.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

import app.routes.import_data._fuel as fuel_import
from tests._fuel_lines import two_fuel_lines

pytestmark = pytest.mark.unit

FUELS = ("gasoline", "e85")


def _build(row: dict[str, Any]) -> str | None:
    """The label the builder gives `row`, settled against a gasoline and E85 car."""
    record, _lines = fuel_import._fuel_record_from_json(
        "1FTFW1ET5DFC10312",
        date(2026, 10, 8),
        row,
        idx=0,
        odometer_km=Decimal("12400"),
        liters=fuel_import._json_decimal(row, "liters"),
        price_per_unit=None,
        settle_for=FUELS,
    )
    return record.fuel_type_used


@pytest.fixture
def relabels(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """Every label the builder hands the relabel, which still answers as it would."""
    seen: list[str | None] = []
    real = fuel_import.settled_fuel_type

    def recording(fuel_type_used: str | None, **kwargs: Any) -> str | None:
        seen.append(fuel_type_used)
        return real(fuel_type_used, **kwargs)

    monkeypatch.setattr(fuel_import, "settled_fuel_type", recording)
    return seen


def test_a_lined_row_is_never_relabelled_and_keeps_its_fuels_label(
    relabels: list[str | None],
) -> None:
    row = {"date": "2026-10-08", "fuel_type_used": "gasoline", "lines": two_fuel_lines()}
    assert (_build(row), relabels) == ("e85", [])


def test_a_single_fuel_row_is_still_relabelled(relabels: list[str | None]) -> None:
    """Regression guard: the skip is for lined rows only."""
    row = {"date": "2026-10-08", "fuel_type_used": "gasoline", "liters": "40.000", "lines": []}
    assert (_build(row), relabels) == ("gasoline", ["gasoline"])
