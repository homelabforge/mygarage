"""The document reads' 422 is published with both of its shapes.

A read that runs out of time, or a photo too big to read, answers 422 with a
string `detail` code. The validation error is a 422 too, published as the
app's own `ValidationProblem`, so a generated client can tell them apart.
"""

from typing import Any

import pytest

from app.main import app

READS = {
    ("/api/vehicles/{vin}/fuel/parse-receipt", "post"): {"read_timed_out", "photo_too_large"},
    ("/api/insurance/parse-pdf", "post"): {
        "read_timed_out",
        "photo_too_large",
        "photo_unreadable",
    },
    ("/api/registration-certificate/parse", "post"): {"read_timed_out", "photo_too_large"},
    ("/api/vehicles/{vin}/registration-certificate", "post"): {
        "read_timed_out",
        "photo_too_large",
    },
}


def _resolve(schema: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if not ref:
        return schema
    return spec["components"]["schemas"][ref.rsplit("/", 1)[-1]]


@pytest.mark.parametrize(("path", "method"), list(READS))
def test_the_422_offers_the_validation_error_and_the_read_codes(path: str, method: str) -> None:
    spec = app.openapi()
    schema = spec["paths"][path][method]["responses"]["422"]["content"]["application/json"][
        "schema"
    ]
    options = schema["anyOf"]
    assert {"$ref": "#/components/schemas/ValidationProblem"} in options
    codes: set[str] = set()
    for option in options:
        detail = _resolve(option, spec).get("properties", {}).get("detail", {})
        codes.update(detail.get("enum", []))
    assert codes == READS[(path, method)]
    assert "ValidationProblem" in spec["components"]["schemas"]
