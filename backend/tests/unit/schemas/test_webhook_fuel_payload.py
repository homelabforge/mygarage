"""The fuel webhook's vocabulary fields say what they take.

A webhook caller (Home Assistant, a shell script) reads the 422 and /openapi.json, not
a form's dropdown. The 422s are plain words now, so the allowed values live in
each field's description, and the short non-code lists in the message too.
"""

import pytest
from pydantic import ValidationError

from app.constants.fuel import FUEL_GRADE_VALUES, FUEL_TYPE_VALUES
from app.main import app
from app.schemas.fuel import CHARGE_LEVEL_VALUES, CHARGE_LOCATION_VALUES, PRICE_BASIS_VALUES
from app.services.fuel_ingest import WebhookFuelPayload


def _described(field: str) -> str:
    schema = app.openapi()["components"]["schemas"]["WebhookFuelPayload"]
    return schema["properties"][field].get("description", "")


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("price_basis", PRICE_BASIS_VALUES),
        ("charge_level", CHARGE_LEVEL_VALUES),
        ("charge_location", CHARGE_LOCATION_VALUES),
        ("fuel_type_used", FUEL_TYPE_VALUES),
        ("diesel_grade", ("onroad", "offroad")),
        ("fuel_grade", FUEL_GRADE_VALUES),
        ("octane", ("50", "150")),
    ],
)
def test_the_docs_list_what_a_vocabulary_field_takes(field: str, values: tuple[str, ...]) -> None:
    described = _described(field)
    assert all(value in described for value in values), (field, described)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("charge_level", "Level 2", "The charging level has to be L1, L2 or DCFC"),
        ("diesel_grade", "on-road", "The diesel grade has to be onroad or offroad"),
    ],
)
def test_a_short_list_of_non_code_values_is_in_the_message(
    field: str, value: str, message: str
) -> None:
    with pytest.raises(ValidationError) as raised:
        WebhookFuelPayload.model_validate({"vin": "truck", field: value})
    assert [e["msg"] for e in raised.value.errors()] == [f"Value error, {message}"]
