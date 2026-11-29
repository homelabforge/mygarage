"""A NULL reading source reads as manual on every response that carries one.

``source`` is nullable on old installs, and a bare ``str`` would 500 the read.
"""

from typing import Any

import pytest
from pydantic import BaseModel

from app.schemas.hours import HoursRecordResponse, NearestHoursResponse
from app.schemas.odometer import NearestOdometerResponse, OdometerRecordResponse

_RECORD = {
    "id": 1,
    "vin": "ML32A5HJ9KH009478",
    "date": "2026-08-01",
    "notes": None,
    "synced": False,
    "created_at": "2026-08-01T09:00:00",
}

CASES: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (OdometerRecordResponse, {**_RECORD, "odometer_km": "4000"}),
    (
        HoursRecordResponse,
        {**_RECORD, "engine_hours": "120.0", "fuel_record_id": None, "service_visit_id": None},
    ),
    (NearestOdometerResponse, {"date": "2026-08-01", "odometer_km": "4000", "days_away": 0}),
    (NearestHoursResponse, {"date": "2026-08-01", "engine_hours": "120.0", "days_away": 0}),
]


@pytest.mark.parametrize(("model", "payload"), CASES, ids=[m.__name__ for m, _ in CASES])
def test_a_null_source_reads_as_manual(model: type[BaseModel], payload: dict[str, Any]) -> None:
    # 3363f9ac: a ValidationError for the hours and nearest responses
    assert getattr(model.model_validate({**payload, "source": None}), "source", None) == "manual"


@pytest.mark.parametrize(("model", "payload"), CASES, ids=[m.__name__ for m, _ in CASES])
def test_a_stored_source_reads_as_stored(model: type[BaseModel], payload: dict[str, Any]) -> None:
    """Only a NULL is rewritten. Mutant: return "manual" for every value."""
    assert getattr(model.model_validate({**payload, "source": "fuel"}), "source", None) == "fuel"
