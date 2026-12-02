"""The 422 bodies the server sends, published in the OpenAPI schema.

FastAPI publishes its own ``HTTPValidationError``
(``{detail: [ValidationError]}``) on every operation with a parameter, but this
app never sends that. A failed request validation goes through
``handle_validation_error`` and answers ``{error, message, details,
request_id?}``; every other 422 (an ``HTTPException(422)``, and the overflow,
ciphertext, not-text, photo too large and read timed out handlers) is
``{detail: "<string>"}``. ``install_error_schemas`` swaps FastAPI's 422 for
those two and drops its components, so the generated client types match the
wire.

Where each ``ValidationProblemItem`` key's type comes from: every key is a
Pydantic error dict key run through ``handle_validation_error``'s conversion.

- ``type`` and ``msg``: strings from Pydantic, kept as they are. A secret-named
  field's validator ``msg`` is swapped for fixed text, still a string.
- ``loc``: a tuple of field names and list indexes. Lists and tuples become
  lists of ``str(v)``, so an index arrives as ``"0"``, never ``0``.
- ``input``: a scalar is kept (a NaN or infinity becomes its string); any
  other object becomes its string; a dict, list or tuple is dropped, and so is
  any input on a secret-named field. So it's a string, number, boolean or null,
  or missing.
- ``ctx``: Pydantic's dict, sent as an object. A finite number, string,
  boolean or null value stays as it is; a Decimal bound goes out as the nearest
  number on the side the bound accepts; anything else (a validator's
  exception, a NaN, a nested object) becomes its string. Dropped on a
  secret-named field.
- ``url``: only on errors re-raised from a model's own ``ValidationError`` (the
  topic map PATCH); FastAPI's own errors leave it out. A string when present.
"""

import copy
import logging
from collections.abc import Iterator
from typing import Any, cast

from fastapi import FastAPI

logger = logging.getLogger(__name__)

_REF = "#/components/schemas/"

#: FastAPI's validation error components, which nothing should reference once
#: the 422s are rewritten.
FASTAPI_ERROR_SCHEMAS = ("HTTPValidationError", "ValidationError")
_FASTAPI_422_REF = f"{_REF}HTTPValidationError"

VALIDATION_PROBLEM_REF = f"{_REF}ValidationProblem"
DETAIL_ERROR_REF = f"{_REF}DetailError"

VALIDATION_PROBLEM_ITEM: dict[str, Any] = {
    "title": "ValidationProblemItem",
    "type": "object",
    "properties": {
        "type": {"type": "string"},
        "loc": {"type": "array", "items": {"type": "string"}},
        "msg": {"type": "string"},
        "input": {
            "anyOf": [
                {"type": "string"},
                {"type": "number"},
                {"type": "boolean"},
                {"type": "null"},
            ]
        },
        "ctx": {
            "type": "object",
            "additionalProperties": {
                "anyOf": [
                    {"type": "string"},
                    {"type": "number"},
                    {"type": "boolean"},
                    {"type": "null"},
                ]
            },
        },
        "url": {"type": "string"},
    },
    "required": ["type", "loc", "msg"],
}

VALIDATION_PROBLEM: dict[str, Any] = {
    "title": "ValidationProblem",
    "type": "object",
    "properties": {
        "error": {"type": "boolean"},
        "message": {"type": "string"},
        "details": {"type": "array", "items": {"$ref": f"{_REF}ValidationProblemItem"}},
        "request_id": {"type": "string"},
    },
    "required": ["error", "message", "details"],
}

DETAIL_ERROR: dict[str, Any] = {
    "title": "DetailError",
    "type": "object",
    "properties": {"detail": {"type": "string"}},
    "required": ["detail"],
}

_COMPONENTS = {
    "ValidationProblemItem": VALIDATION_PROBLEM_ITEM,
    "ValidationProblem": VALIDATION_PROBLEM,
    "DetailError": DETAIL_ERROR,
}


def _default_422() -> dict[str, Any]:
    """A fresh copy per operation, so nothing shares one dict."""
    return {
        "description": "Validation error, or a request the server refused",
        "content": {
            "application/json": {
                "schema": {"anyOf": [{"$ref": VALIDATION_PROBLEM_REF}, {"$ref": DETAIL_ERROR_REF}]}
            }
        },
    }


def _refs(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in cast("dict[str, object]", node).items():
            if key == "$ref" and isinstance(value, str):
                yield value
            else:
                yield from _refs(value)
    elif isinstance(node, list):
        for value in cast("list[object]", node):
            yield from _refs(value)


def publish_error_schemas(schema: dict[str, Any]) -> None:
    """Rewrite an OpenAPI schema in place so every 422 says what the server sends.

    FastAPI's own 422 becomes ``anyOf: [ValidationProblem, DetailError]``. A 422
    a route declared itself (``document_read_422``) is left alone. No 422 is
    added where there wasn't one.

    Raises:
        RuntimeError: If a component name is already taken by something else, or
            anything still refers to FastAPI's validation error afterwards.
    """
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    for name, body in _COMPONENTS.items():
        if components.get(name, body) != body:
            raise RuntimeError(f"OpenAPI component {name} already exists with another shape")
        components[name] = copy.deepcopy(body)

    rewritten = 0
    paths: dict[str, dict[str, dict[str, Any]]] = schema.get("paths", {})
    for item in paths.values():
        for operation in item.values():
            responses: dict[str, Any] = operation.get("responses", {})
            content: dict[str, Any] = responses.get("422", {}).get("content", {})
            if content.get("application/json", {}).get("schema") == {"$ref": _FASTAPI_422_REF}:
                responses["422"] = _default_422()
                rewritten += 1

    for name in FASTAPI_ERROR_SCHEMAS:
        components.pop(name, None)
    stale = {f"{_REF}{name}" for name in FASTAPI_ERROR_SCHEMAS} & set(_refs(schema))
    if stale:
        raise RuntimeError(f"OpenAPI schema still refers to {sorted(stale)} after the 422 rewrite")
    logger.debug("Published the app's 422 bodies on %d operations", rewritten)


def install_error_schemas(app: FastAPI) -> None:
    """Make ``app.openapi()`` publish the app's real 422 bodies.

    The first call builds FastAPI's schema, rewrites it with
    ``publish_error_schemas`` and caches it on ``app.openapi_schema`` as before.
    """
    build = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = build()
        # FastAPI just cached it unrewritten; clear that so a failed rewrite isn't served next time.
        app.openapi_schema = None
        publish_error_schemas(schema)
        app.openapi_schema = schema
        return schema

    app.openapi = openapi
