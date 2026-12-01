"""Every 422 the API publishes describes the body the server actually sends.

A request that fails validation answers `{error, message, details, request_id?}`
(`handle_validation_error`); every other 422 is `{detail: "<string>"}`. The
schema used to publish FastAPI's `{detail: [...]}` for all of them, so the
generated client types described a body nobody sends.

Real responses are checked against the published schema with the small checker
below. It knows only the keywords these schemas use and refuses any other, so a
schema change can't slip a keyword past it unchecked.
"""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.main import app
from app.utils.openapi_errors import install_error_schemas, publish_error_schemas

REF_PREFIX = "#/components/schemas/"
VALIDATION_PROBLEM = {"$ref": f"{REF_PREFIX}ValidationProblem"}
DETAIL_ERROR = {"$ref": f"{REF_PREFIX}DetailError"}
FASTAPI_COMPONENTS = ("HTTPValidationError", "ValidationError")

#: The keywords the checker evaluates, and the ones it reads past.
CHECKED = frozenset({"type", "properties", "required", "items", "anyOf", "$ref", "enum"})
IGNORED = frozenset({"title", "description"})

TYPES: dict[str, Callable[[object], bool]] = {
    "string": lambda v: isinstance(v, str),
    # bool is an int in Python but not a number in JSON.
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
}


class UncheckedKeywordError(AssertionError):
    """A schema uses a keyword the checker doesn't evaluate."""


def _resolve(ref: str, spec: dict[str, Any]) -> dict[str, Any]:
    assert ref.startswith(REF_PREFIX), ref
    return spec["components"]["schemas"][ref.removeprefix(REF_PREFIX)]


def vet(schema: dict[str, Any], spec: dict[str, Any], seen: set[str] | None = None) -> None:
    """Walk the whole schema, refs included, and refuse any keyword the checker can't evaluate."""
    seen = set() if seen is None else seen
    unknown = set(schema) - CHECKED - IGNORED
    if unknown:
        raise UncheckedKeywordError(f"unchecked keyword(s) {sorted(unknown)} in {schema}")
    if "type" in schema and not (isinstance(schema["type"], str) and schema["type"] in TYPES):
        raise UncheckedKeywordError(f"unchecked type {schema['type']!r}")
    if "$ref" in schema:
        ref = schema["$ref"]
        if ref not in seen:
            seen.add(ref)
            vet(_resolve(ref, spec), spec, seen)
    for sub in schema.get("properties", {}).values():
        vet(sub, spec, seen)
    if "items" in schema:
        vet(schema["items"], spec, seen)
    for sub in schema.get("anyOf", []):
        vet(sub, spec, seen)


def _matches(value: object, schema: dict[str, Any], spec: dict[str, Any]) -> bool:
    if "$ref" in schema and not _matches(value, _resolve(schema["$ref"], spec), spec):
        return False
    if "type" in schema and not TYPES[schema["type"]](value):
        return False
    if "enum" in schema and not any(
        type(value) is type(option) and value == option for option in schema["enum"]
    ):
        return False
    if "anyOf" in schema and not any(_matches(value, sub, spec) for sub in schema["anyOf"]):
        return False
    if isinstance(value, dict):
        if any(key not in value for key in schema.get("required", [])):
            return False
        for key, sub in schema.get("properties", {}).items():
            if key in value and not _matches(value[key], sub, spec):
                return False
    if isinstance(value, list) and "items" in schema:
        if not all(_matches(item, schema["items"], spec) for item in value):
            return False
    return True


def check(value: object, schema: dict[str, Any], spec: dict[str, Any]) -> bool:
    """Whether `value` matches `schema`; raises if the schema uses a keyword left unchecked."""
    vet(schema, spec)
    return _matches(value, schema, spec)


def _operations(spec: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            yield path, method, operation


def _published_422(spec: dict[str, Any], path: str, method: str) -> dict[str, Any]:
    response = spec["paths"][path][method]["responses"]["422"]
    return response["content"]["application/json"]["schema"]


def _refs(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                yield value
            else:
                yield from _refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _refs(value)


def test_every_published_422_offers_the_validation_problem() -> None:
    spec = app.openapi()
    with_422 = [(p, m, op) for p, m, op in _operations(spec) if "422" in op["responses"]]
    assert len(with_422) > 300, "every route with a parameter publishes a 422"
    for path, method, operation in with_422:
        options = _published_422(spec, path, method)["anyOf"]
        assert options[0] == VALIDATION_PROBLEM, (path, method)
        assert len(options) == 2, (path, method)
        other = options[1]
        if other.get("title") == "DocumentReadError":
            continue
        assert other == DETAIL_ERROR, (path, method)
        assert operation["responses"]["422"]["description"] == "Validation error", (path, method)


def test_fastapis_validation_error_is_gone() -> None:
    spec = app.openapi()
    for name in FASTAPI_COMPONENTS:
        assert name not in spec["components"]["schemas"]
        assert f"{REF_PREFIX}{name}" not in set(_refs(spec))


def test_every_published_422_uses_only_checked_keywords() -> None:
    spec = app.openapi()
    for path, method, operation in _operations(spec):
        if "422" in operation["responses"]:
            vet(_published_422(spec, path, method), spec)


async def test_a_real_validation_422_matches_its_published_schema(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """A nested list index in `loc` and a constraint's `ctx`, as the handler sends them."""
    vin = test_vehicle["vin"]
    response = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={"date": "2026-01-01", "line_items": [{"description": "Oil", "cost": -1}]},
        headers=auth_headers,
    )

    assert response.status_code == 422, response.text
    body = response.json()
    (error,) = [e for e in body["details"] if e["loc"][-1] == "cost"]
    assert error["loc"] == ["body", "line_items", "0", "cost"]
    assert isinstance(error["ctx"], str)
    spec = app.openapi()
    published = _published_422(spec, "/api/vehicles/{vin}/service-visits", "post")
    assert check(body, published, spec)

    # The same error with FastAPI's types (an int index, a dict ctx) isn't what we send.
    lying = {**body, "details": [{**error, "loc": ["body", "line_items", 0, "cost"]}]}
    assert not check(lying, published, spec)
    lying = {**body, "details": [{**error, "ctx": {"ge": 0}}]}
    assert not check(lying, published, spec)


async def test_a_real_string_detail_422_matches_its_published_schema(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    response = await client.put(
        "/api/settings/no_such_setting", json={"value": "x"}, headers=auth_headers
    )

    assert response.status_code == 422, response.text
    body = response.json()
    assert body == {"detail": "Setting 'no_such_setting' cannot be written through this API"}
    spec = app.openapi()
    assert check(body, _published_422(spec, "/api/settings/{key}", "put"), spec)


def test_the_checker_rejects_fastapis_validation_shape() -> None:
    spec = app.openapi()
    fastapi_body = {
        "detail": [{"loc": ["body", "date"], "msg": "Field required", "type": "missing"}]
    }
    published = _published_422(spec, "/api/vehicles/{vin}/service-visits", "post")
    assert not check(fastapi_body, published, spec)


def test_the_checker_refuses_a_keyword_it_does_not_check() -> None:
    with pytest.raises(UncheckedKeywordError):
        check(1, {"type": "integer", "minimum": 0}, {})
    with pytest.raises(UncheckedKeywordError):
        check(1, {"type": ["integer", "null"]}, {})


def _tiny_spec(responses: dict[str, Any]) -> dict[str, Any]:
    return {
        "paths": {"/x": {"post": {"responses": responses}}},
        "components": {"schemas": {"HTTPValidationError": {}, "ValidationError": {}}},
    }


FASTAPI_422 = {
    "description": "Validation Error",
    "content": {"application/json": {"schema": {"$ref": f"{REF_PREFIX}HTTPValidationError"}}},
}


def test_the_rewrite_leaves_an_operation_without_a_422_alone() -> None:
    spec = _tiny_spec({"200": {"description": "ok"}})
    publish_error_schemas(spec)
    assert spec["paths"]["/x"]["post"]["responses"] == {"200": {"description": "ok"}}
    assert "HTTPValidationError" not in spec["components"]["schemas"]


def test_the_rewrite_keeps_a_422_a_route_declared() -> None:
    declared = {
        "description": "Mine",
        "content": {"application/json": {"schema": {"anyOf": [VALIDATION_PROBLEM]}}},
    }
    spec = _tiny_spec({"422": declared})
    publish_error_schemas(spec)
    assert spec["paths"]["/x"]["post"]["responses"]["422"] == declared


def test_the_rewrite_fails_loudly_on_a_ref_it_did_not_rewrite() -> None:
    stray = {
        "description": "Mine",
        "content": {
            "application/json": {"schema": {"anyOf": [{"$ref": f"{REF_PREFIX}ValidationError"}]}}
        },
    }
    with pytest.raises(RuntimeError, match="still refers"):
        publish_error_schemas(_tiny_spec({"422": stray}))


def test_the_rewrite_refuses_to_overwrite_a_component_of_the_same_name() -> None:
    spec = _tiny_spec({"422": FASTAPI_422})
    spec["components"]["schemas"]["DetailError"] = {"type": "string"}
    with pytest.raises(RuntimeError, match="DetailError"):
        publish_error_schemas(spec)


def test_a_failed_rewrite_is_not_cached() -> None:
    probe = FastAPI()

    @probe.post("/x/{n}")
    async def handler(n: int) -> None: ...

    # A declared 422 the rewrite leaves alone, still pointing at FastAPI's component.
    stray_422 = {
        "description": "Mine",
        "content": {
            "application/json": {
                "schema": {"anyOf": [{"$ref": f"{REF_PREFIX}HTTPValidationError"}]}
            }
        },
    }

    @probe.post("/y", responses={422: stray_422})
    async def stray() -> None: ...

    install_error_schemas(probe)
    with pytest.raises(RuntimeError):
        probe.openapi()
    assert probe.openapi_schema is None
    with pytest.raises(RuntimeError):
        probe.openapi()
