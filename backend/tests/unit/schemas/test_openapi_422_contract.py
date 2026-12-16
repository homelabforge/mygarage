"""Every 422 the API publishes describes the body the server actually sends.

A request that fails validation answers `{error, message, details, request_id?}`
(`handle_validation_error`); every other 422 is `{detail: "<string>"}`. The
schema used to publish FastAPI's `{detail: [...]}` for all of them, so the
generated client types described a body nobody sends.

Real responses are checked against the published schema with the small checker
below. It knows only the keywords these schemas use and refuses any other, so a
schema change can't slip a keyword past it unchecked.
"""

import ast
import builtins
import collections
import collections.abc
import copy
import functools
import importlib
import inspect
import json
import operator
import textwrap
import types
import typing
import warnings
from collections.abc import AsyncGenerator, Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from starlette import status as starlette_status
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse as StarletteJSONResponse
from starlette.responses import Response as StarletteResponse

from app.main import app
from app.models.livelink_device import LiveLinkDevice
from app.models.livelink_topic_map import LiveLinkTopicMap
from app.utils import openapi_errors
from app.utils.openapi_errors import install_error_schemas, publish_error_schemas

REF_PREFIX = "#/components/schemas/"
VALIDATION_PROBLEM = {"$ref": f"{REF_PREFIX}ValidationProblem"}
DETAIL_ERROR = {"$ref": f"{REF_PREFIX}DetailError"}
FASTAPI_COMPONENTS = ("HTTPValidationError", "ValidationError")
DEFAULT_422_DESCRIPTION = "Validation error, or a request the server refused"

#: The keywords the checker evaluates, and the ones it reads past.
CHECKED = frozenset(
    {"type", "properties", "required", "items", "anyOf", "$ref", "enum", "additionalProperties"}
)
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
    extra = schema.get("additionalProperties")
    if extra is not None and not isinstance(extra, dict):
        raise UncheckedKeywordError(f"unchecked additionalProperties {extra!r}")
    if isinstance(extra, dict):
        vet(cast("dict[str, Any]", extra), spec, seen)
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
        properties = schema.get("properties", {})
        for key, sub in properties.items():
            if key in value and not _matches(value[key], sub, spec):
                return False
        extra = schema.get("additionalProperties")
        if extra is not None and not all(
            _matches(item, extra, spec) for key, item in value.items() if key not in properties
        ):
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
        assert operation["responses"]["422"]["description"] == DEFAULT_422_DESCRIPTION, (
            path,
            method,
        )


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
    assert error["ctx"] == {"ge": 0}
    spec = app.openapi()
    published = _published_422(spec, "/api/vehicles/{vin}/service-visits", "post")
    assert check(body, published, spec)

    # The same error with FastAPI's int index, or a ctx we don't send, isn't what we send.
    lying = {**body, "details": [{**error, "loc": ["body", "line_items", 0, "cost"]}]}
    assert not check(lying, published, spec)
    lying = {**body, "details": [{**error, "ctx": "{'ge': 0}"}]}
    assert not check(lying, published, spec)
    lying = {**body, "details": [{**error, "ctx": {"ge": {"value": 0}}}]}
    assert not check(lying, published, spec)


async def test_a_bounded_metric_field_422_sends_its_bound_as_a_number(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """The form says the bound in the user's units, so `ctx.le` has to be a number it can convert."""
    vin = test_vehicle["vin"]
    response = await client.post(
        f"/api/vehicles/{vin}/odometer",
        json={"vin": vin, "date": "2026-01-01", "odometer_km": 100000000},
        headers=auth_headers,
    )

    assert response.status_code == 422, response.text
    body = response.json()
    (error,) = body["details"]
    assert error["loc"] == ["body", "odometer_km"]
    assert error["type"] == "less_than_equal"
    assert error["ctx"] == {"le": 99999999.99}
    spec = app.openapi()
    assert check(body, _published_422(spec, "/api/vehicles/{vin}/odometer", "post"), spec)


async def test_a_bad_path_number_422_matches_its_published_schema(
    client: AsyncClient, auth_headers: dict[str, str], test_vehicle: dict[str, object]
) -> None:
    """The rejected path value comes back as `input`, a string."""
    vin = test_vehicle["vin"]
    response = await client.get(f"/api/vehicles/{vin}/service-visits/abc", headers=auth_headers)

    assert response.status_code == 422, response.text
    body = response.json()
    (error,) = body["details"]
    assert error["loc"] == ["path", "visit_id"]
    assert error["input"] == "abc"
    spec = app.openapi()
    published = _published_422(spec, "/api/vehicles/{vin}/service-visits/{visit_id}", "get")
    assert check(body, published, spec)


async def test_a_missing_query_422_matches_its_published_schema(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    """A missing parameter's `input` is null."""
    response = await client.get("/api/search", headers=auth_headers)

    assert response.status_code == 422, response.text
    body = response.json()
    (error,) = body["details"]
    assert error["loc"] == ["query", "q"]
    assert error["input"] is None
    spec = app.openapi()
    assert check(body, _published_422(spec, "/api/search", "get"), spec)


TOPIC_MAP_DEVICE = "t422probe"


@pytest_asyncio.fixture
async def _topic_map_cleanup(db_session: AsyncSession) -> AsyncGenerator[None]:
    """Drop the probe's map and device, before and after."""

    async def wipe() -> None:
        await db_session.execute(
            delete(LiveLinkTopicMap).where(LiveLinkTopicMap.device_id == TOPIC_MAP_DEVICE)
        )
        await db_session.execute(
            delete(LiveLinkDevice).where(LiveLinkDevice.device_id == TOPIC_MAP_DEVICE)
        )
        await db_session.commit()

    await wipe()
    yield
    await wipe()


async def test_a_topic_map_patch_422_carries_a_url_and_matches_its_published_schema(
    client: AsyncClient, auth_headers: dict[str, str], _topic_map_cleanup: None
) -> None:
    """The PATCH re-raises the model's own errors, which keep Pydantic's `url`."""
    with patch("app.routes.livelink_admin.mqtt_subscriber.reload", new=AsyncMock()):
        created = await client.post(
            "/api/livelink/topic-maps",
            json={
                "device_id": TOPIC_MAP_DEVICE,
                "topic": "mygarage/probe/t422/level",
                "param_key": "T422_LEVEL",
                "unit": "%",
            },
            headers=auth_headers,
        )
        assert created.status_code == 201, created.text
        response = await client.patch(
            f"/api/livelink/topic-maps/{created.json()['id']}",
            json={"param_key": None},
            headers=auth_headers,
        )

    assert response.status_code == 422, response.text
    body = response.json()
    (error,) = body["details"]
    assert isinstance(error["url"], str)
    spec = app.openapi()
    published = _published_422(spec, "/api/livelink/topic-maps/{map_id}", "patch")
    assert check(body, published, spec)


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
    with pytest.raises(UncheckedKeywordError):
        check({}, {"type": "object", "additionalProperties": False}, {})
    with pytest.raises(UncheckedKeywordError):
        check({}, {"type": "object", "additionalProperties": {"type": "string", "format": "x"}}, {})


def test_the_checker_reads_additional_properties() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}},
        "additionalProperties": {"type": "number"},
    }
    assert check({"a": "x", "b": 1}, schema, {})
    assert not check({"a": "x", "b": "1"}, schema, {})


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


def test_the_rewritten_schema_is_built_once(monkeypatch: pytest.MonkeyPatch) -> None:
    probe = FastAPI()

    @probe.post("/x/{n}")
    async def handler(n: int) -> None: ...

    calls: list[dict[str, Any]] = []
    real = openapi_errors.publish_error_schemas

    def counting(schema: dict[str, Any]) -> None:
        calls.append(schema)
        real(schema)

    monkeypatch.setattr(openapi_errors, "publish_error_schemas", counting)
    install_error_schemas(probe)
    first = probe.openapi()

    assert probe.openapi() is first
    assert probe.openapi_schema is first
    assert len(calls) == 1


# Every non-validation 422 is published as `DetailError`, a string `detail`. This
# reads the source so a new 422 with a dict or list detail fails here, not in a
# client. A bare name, a subscript or a call is resolved on its module and must
# be a str, a dict of str, or a function that returns str. Anything it can't pin
# down (a status, a splat, a plain body) counts against it.

#: Responses whose body is the JSON of their `content`.
JSON_RESPONSES = frozenset({"JSONResponse", "ORJSONResponse", "UJSONResponse"})
#: Responses that send `content` as is, so a 422 body has to be `json.dumps`'d by hand.
PLAIN_RESPONSES = frozenset(
    {
        "Response",
        "PlainTextResponse",
        "HTMLResponse",
        "RedirectResponse",
        "StreamingResponse",
        "FileResponse",
    }
)
#: The one 422 that isn't `{detail}`: the validation envelope itself.
ENVELOPE_SITES = frozenset({("app/utils/error_handlers.py", "validation_error")})
#: Exception builders whose own body is checked, but whose calls are accepted
#: as that exception rather than an unproven response.
EXCEPTION_HELPERS = frozenset({"_login_error", "_factor_error"})
#: Helpers that hand their caller's status to a JSONResponse. The response inside
#: is skipped, and every call to them has to pass a status that isn't 422:
#: name -> (the file they live in, the status keyword, its position, its default).
STATUS_PASSTHROUGH = {
    "generic_error": ("app/utils/error_handlers.py", "status_code", 0, 500),
}


def _fixed_status(node: ast.expr) -> int | None:
    """The status code `node` spells, or None when it can't be pinned down."""
    if isinstance(node, ast.Constant):
        value = node.value
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
    if not isinstance(name, str):
        return None
    # Old spellings like HTTP_422_UNPROCESSABLE_ENTITY still resolve, with a warning.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        code = getattr(starlette_status, name, None)
    return code if isinstance(code, int) else None


def _maybe_422(node: ast.expr | None, default: int) -> bool:
    if node is None:
        return default == 422
    return _fixed_status(node) in (None, 422)


def _has_splat(call: ast.Call) -> bool:
    return any(kw.arg is None for kw in call.keywords) or any(
        isinstance(arg, ast.Starred) for arg in call.args
    )


def _returns_str(value: object) -> bool:
    if not callable(value):
        return False
    try:
        return typing.get_type_hints(value).get("return") is str
    except TypeError, NameError:
        return False


#: What a name resolves to when it can't be pinned to one object: a parameter, a
#: loop variable, a name bound twice, a class defined inside a function, a
#: snippet with no module, an import that fails.
UNRESOLVED = object()


def _local_function() -> None:
    """Stands in for a function defined inside another: callable, never a class."""


class _Frame(dict[str, list[ast.AST]]):
    """One function's bindings (`_bindings`), with the function they're in."""

    def __init__(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> None:
        super().__init__()
        self.node = node


def _bindings(
    scope: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda,
) -> _Frame:
    """Every name a function binds, with the node that binds it.

    A nested function or class counts as its name only, since its body is its
    own scope. Comprehension names are lumped in, which can only leave a
    shadowed name unresolved (so it fails, never passes).
    """
    found = _Frame(scope)

    def add(name: str, how: ast.AST) -> None:
        found.setdefault(name, []).append(how)

    args = scope.args
    for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
        if arg is not None:
            add(arg.arg, arg)
    todo: list[ast.AST] = [scope.body] if isinstance(scope, ast.Lambda) else list(scope.body)
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            add(node.name, node)
            todo.extend(node.decorator_list)
            continue
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name):
                # A plain `x = <expr>` is followed to what it assigns.
                add(targets[0].id, node)
                todo.append(node.value)
                continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                add(alias.asname or alias.name.split(".", 1)[0], node)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for name in node.names:
                add(name, node)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            add(node.id, node)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            add(node.name, node)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            add(node.name, node)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            add(node.rest, node)
        todo.extend(ast.iter_child_nodes(node))
    return found


def _import_target(
    node: ast.Import | ast.ImportFrom, name: str, module: ModuleType | None
) -> object:
    """What a function-local import binds `name` to, found by doing the import."""
    alias = next(a for a in node.names if (a.asname or a.name.split(".", 1)[0]) == name)
    try:
        if isinstance(node, ast.Import):
            return importlib.import_module(alias.name if alias.asname else name)
        package = module.__package__ if module is not None else None
        if node.level and not package:
            return UNRESOLVED
        home = importlib.import_module("." * node.level + (node.module or ""), package)
        if hasattr(home, alias.name):
            return getattr(home, alias.name)
        return importlib.import_module(f"{home.__name__}.{alias.name}")
    except ImportError:
        return UNRESOLVED


class _Either:
    """What `a if test else b` names: either one, so a call is judged for both."""

    def __init__(self, options: tuple[object, ...]) -> None:
        self.options = options


class _Scope:
    """Name lookup at one call: the enclosing functions, the module, then builtins."""

    def __init__(
        self,
        module: ModuleType | None,
        frames: list[_Frame],
        assigns: dict[str, list[ast.stmt]] | None = None,
    ) -> None:
        self.module = module
        self.frames = frames
        # The module's own top-level assignments, by the name they bind.
        self.assigns = assigns or {}

    def local(self, name: str) -> tuple[list[ast.AST], _Scope] | None:
        """How the nearest enclosing function binds `name`, and the scope that
        binding sees (its own function and the ones around it), or None."""
        for index in range(len(self.frames) - 1, -1, -1):
            if name in self.frames[index]:
                inner = _Scope(self.module, self.frames[: index + 1], self.assigns)
                return self.frames[index][name], inner
        return None

    def assigned(self, name: str) -> tuple[ast.expr, _Scope] | None:
        """The value of the one plain assignment that binds `name` locally, with
        the scope it's read in."""
        found = self.local(name)
        if found is None or len(found[0]) != 1:
            return None
        statement = found[0][0]
        if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None:
            return statement.value, found[1]
        return None

    def resolve(
        self, node: ast.expr, following: frozenset[tuple[int, str]] = frozenset()
    ) -> object:
        """The object `node` names, through local imports and assignments, or UNRESOLVED.
        A name that leads back to itself names nothing it can find (UNRESOLVED)."""
        if isinstance(node, ast.Attribute):
            owner = self.resolve(node.value, following)
            return UNRESOLVED if owner is UNRESOLVED else getattr(owner, node.attr, UNRESOLVED)
        if isinstance(node, ast.IfExp):
            options = (self.resolve(node.body, following), self.resolve(node.orelse, following))
            return _Either(options)
        if not isinstance(node, ast.Name):
            return UNRESOLVED
        found = self.local(node.id)
        if found is None:
            if self.module is not None and hasattr(self.module, node.id):
                return getattr(self.module, node.id)
            return getattr(builtins, node.id, UNRESOLVED)
        how, where = found
        if len(how) != 1:
            return UNRESOLVED
        key = (len(where.frames), node.id)
        if key in following:
            return UNRESOLVED
        statement = how[0]
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            return _import_target(statement, node.id, self.module)
        if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None:
            # Read the value where it was assigned, not from the call's inner functions.
            return where.resolve(statement.value, following | {key})
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return _local_function
        return UNRESOLVED


def _is_text(
    node: ast.expr, scope: _Scope, following: frozenset[tuple[int, str]] = frozenset()
) -> bool:
    """Whether `node` can only ever be a str. A name that leads back to itself isn't."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _is_text(node.left, scope, following) and _is_text(node.right, scope, following)
    if isinstance(node, ast.Call) and not node.keywords:
        func = node.func
        if isinstance(func, ast.Name) and func.id == "str":
            return True
        if isinstance(func, ast.Attribute) and func.attr == "join":
            return _is_text(func.value, scope, following)
        if isinstance(func, ast.Name):
            return _returns_str(scope.resolve(func))
        return False
    if isinstance(node, ast.Name):
        assigned = scope.assigned(node.id)
        if assigned is not None:
            key = (len(assigned[1].frames), node.id)
            return key not in following and _is_text(assigned[0], assigned[1], following | {key})
        return isinstance(scope.resolve(node), str)
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        table = scope.resolve(node.value)
        if not isinstance(table, dict):
            return False
        values = cast("dict[object, object]", table).values()
        return bool(table) and all(isinstance(v, str) for v in values)
    return False


def _arg(call: ast.Call, keyword: str, position: int) -> ast.expr | None:
    for kw in call.keywords:
        if kw.arg == keyword:
            return kw.value
    return call.args[position] if len(call.args) > position else None


class _Calls(ast.NodeVisitor):
    """Every call, with the function it sits in, its scope and whether it's raised or
    returned (a response has to be returned to be sent): `returned` is the return
    value itself, awaited or not; `leaves` is any way its result leaves the
    function (`_leaving`). `pin` is a handler's exception parameter when every
    registration of it is an int other than 422 and it only reads the exception
    (`_pinned`): a status a call takes from that exception is then a registered
    one. Else None."""

    def __init__(
        self,
        module: ModuleType | None,
        assigns: dict[str, list[ast.stmt]] | None = None,
        registered: dict[str, list[int | None]] | None = None,
    ) -> None:
        self.module = module
        self.assigns = assigns or {}
        self.registered = registered or {}
        self.owner = ""
        self.frames: list[_Frame] = []
        self.pins: list[str | None] = []
        self.raised: set[int] = set()
        self.returned: set[int] = set()
        self.leaves: set[int] = set()
        self.found: list[tuple[str, ast.Call, _Scope, bool, bool, bool, str | None]] = []

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for outside in [*node.decorator_list, *node.args.defaults, *node.args.kw_defaults]:
            if outside is not None:
                self.visit(outside)
        outer, self.owner = self.owner, node.name
        frame = _bindings(node)
        self.frames.append(frame)
        # Marked up front: a call assigned to a name is visited before its `return`.
        leaving = _leaving(node)
        self.leaves |= leaving
        self.pins.append(_pinned(node, self.registered, leaving))
        for each in _own_nodes(node):
            if isinstance(each, ast.Return):
                value = each.value.value if isinstance(each.value, ast.Await) else each.value
                if isinstance(value, ast.Call):
                    self.returned.add(id(value))
        for statement in node.body:
            self.visit(statement)
        self.pins.pop()
        self.frames.pop()
        self.owner = outer

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        frame = _bindings(node)
        self.frames.append(frame)
        self.pins.append(None)
        # A lambda hands its body back, like a `return`.
        self.leaves |= _leaving(node)
        self.visit(node.body)
        self.pins.pop()
        self.frames.pop()

    def visit_Raise(self, node: ast.Raise) -> None:
        if isinstance(node.exc, ast.Call):
            self.raised.add(id(node.exc))
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        scope = _Scope(self.module, list(self.frames), self.assigns)
        raised, returned = id(node) in self.raised, id(node) in self.returned
        pin = self.pins[-1] if self.pins else None
        self.found.append((self.owner, node, scope, raised, returned, id(node) in self.leaves, pin))
        self.generic_visit(node)


def _int_literal(node: ast.expr | None) -> int | None:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    return None


def _registration(call: ast.Call, handler: bool) -> tuple[ast.expr | None, ast.expr | None]:
    """What a registration call names: the status or class, and (for
    `add_exception_handler`) the handler, positional or by keyword."""
    keywords = {kw.arg: kw.value for kw in call.keywords}
    status = call.args[0] if call.args else keywords.get("exc_class_or_status_code")
    if not handler:
        return status, None
    return status, call.args[1] if len(call.args) > 1 else keywords.get("handler")


def _registered_statuses(tree: ast.AST) -> dict[str, list[int | None]]:
    """Every `add_exception_handler(..., handler)` in a module, by the handler's name:
    an int literal's status, or None for anything else (a class, a name)."""
    found: dict[str, list[int | None]] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_exception_handler"
        ):
            status, handler = _registration(node, handler=True)
            if isinstance(handler, ast.Name):
                found.setdefault(handler.id, []).append(_int_literal(status))
    return found


def _handler_statuses(
    func: ast.FunctionDef | ast.AsyncFunctionDef, registered: dict[str, list[int | None]]
) -> list[int | None]:
    """Every registration of a function as an exception handler: each
    `exception_handler` decorator on it and each `add_exception_handler` naming it,
    as an int literal's status or None (a class, a name). Empty for any other function."""
    statuses = [
        _int_literal(_registration(decorator, handler=False)[0])
        for decorator in func.decorator_list
        if isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr == "exception_handler"
    ]
    return [*statuses, *registered.get(func.name, [])]


def _pinned(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    registered: dict[str, list[int | None]],
    leaving: set[int],
) -> str | None:
    """A handler's exception parameter when its status is pinned: every registration is
    an int literal other than 422 and the handler only reads the exception. Else None."""
    statuses = _handler_statuses(func, registered)
    exc = _exception_parameter(func)
    if not statuses or any(status is None or status == 422 for status in statuses):
        return None
    if exc is None or not _exception_only_read(func, exc, leaving):
        return None
    return exc


def _exception_only_read(
    func: ast.FunctionDef | ast.AsyncFunctionDef, exc: str, leaving: set[int]
) -> bool:
    """Whether a handler only reads its exception: what it reads through it is read,
    and the exception (or something read off it) goes only into a call whose result
    leaves with the exception's status, the one the pin covers. Rebinding it, storing,
    augmenting or deleting through it, calling a method on it, aliasing it or handing
    it anywhere else (`setattr`, `vars`, a helper) means it can be changed."""
    parents = {id(child): node for node in ast.walk(func) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(func):
        if not (isinstance(node, ast.Name) and node.id == exc):
            continue
        top: ast.expr = node
        while True:
            parent = parents.get(id(top))
            if not (isinstance(parent, ast.Attribute | ast.Subscript) and parent.value is top):
                break
            top = parent
        if not isinstance(top.ctx, ast.Load):
            return False  # rebound, or stored, augmented or deleted through
        holder = parents.get(id(top))
        if isinstance(holder, ast.keyword):
            holder = parents.get(id(holder))
        if isinstance(holder, ast.Call) and holder.func is not top:
            if id(holder) in leaving and _takes_the_exceptions_status(holder, exc):
                continue
            return False
        if top is node or isinstance(holder, ast.Call):
            return False  # aliased, compared, handed on, or a method called on it
    return True


def _exception_parameter(func: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """The name a handler's exception comes in as: its second parameter (`request, exc`)."""
    params = [*func.args.posonlyargs, *func.args.args]
    return params[1].arg if len(params) > 1 else None


def _the_exceptions_status(node: ast.expr, exc: str) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "status_code"
        and isinstance(node.value, ast.Name)
        and node.value.id == exc
    )


def _takes_the_exceptions_status(call: ast.Call, exc: str) -> bool:
    """Whether a call's status is the handled exception's, so the handler's registered
    one: `status_code=exc.status_code`, or the exception handed to a builder that
    reads its status (`http_exception_handler(request, exc)`). A status spelled out,
    or a call that isn't handed the exception, is judged like anywhere else."""
    statuses = [kw.value for kw in call.keywords if kw.arg == "status_code"]
    if statuses:
        return all(_the_exceptions_status(value, exc) for value in statuses)
    if any(_the_exceptions_status(arg, exc) for arg in call.args):
        return True
    if any(_int_literal(arg) is not None for arg in call.args):
        return False
    values = [*call.args, *(kw.value for kw in call.keywords)]
    return any(isinstance(value, ast.Name) and value.id == exc for value in values)


def _own_nodes(func: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterator[ast.AST]:
    """A function's own nodes, not those of the functions and lambdas inside it."""
    todo: list[ast.AST] = list(func.body)
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            todo.extend(ast.iter_child_nodes(node))


def _value_parts(value: ast.expr) -> Iterator[ast.expr]:
    """What a value is made of, as far as what leaves with it: the value, awaited or
    not, either arm of a conditional or `or`, a container's items, a comprehension's
    element, and the name an item or attribute read is read off."""
    todo: list[ast.expr] = [value]
    while todo:
        each = todo.pop()
        yield each
        if isinstance(each, ast.Await | ast.Starred | ast.NamedExpr):
            todo.append(each.value)
        elif isinstance(each, ast.IfExp):
            todo.extend([each.body, each.orelse])
        elif isinstance(each, ast.BoolOp):
            todo.extend(each.values)
        elif isinstance(each, ast.Tuple | ast.List | ast.Set):
            todo.extend(each.elts)
        elif isinstance(each, ast.Dict):
            for key in each.keys:
                if key is not None:  # a `**splat` has no key
                    todo.append(key)
            todo.extend(each.values)
        elif isinstance(each, ast.ListComp | ast.SetComp | ast.GeneratorExp):
            todo.append(each.elt)
        elif isinstance(each, ast.DictComp):
            todo.extend(part for part in (each.key, each.value) if isinstance(part, ast.expr))
        elif isinstance(each, ast.Attribute | ast.Subscript):
            todo.append(each.value)


def _root_name(node: ast.expr) -> str | None:
    """The name an attribute or item chain hangs off (`out` in `out.items[k]`)."""
    while isinstance(node, ast.Attribute | ast.Subscript):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _flowing_parts(target: ast.expr, value: ast.expr, name: str) -> list[ast.expr]:
    """What an assignment hands `name` in `target`: the value, or its own item when a
    literal tuple or list is unpacked item by item."""
    if isinstance(target, ast.Tuple | ast.List) and isinstance(value, ast.Tuple | ast.List):
        plain = not any(isinstance(e, ast.Starred) for e in [*target.elts, *value.elts])
        if plain and len(target.elts) == len(value.elts):
            return [
                part
                for item, part in zip(target.elts, value.elts, strict=True)
                if any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(item))
            ]
    return [value]


def _leaving(func: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> set[int]:
    """Every value whose result leaves the function, followed to a fixpoint. It leaves
    when it's returned, yielded or a lambda's body; when it flows into a local name
    that leaves (assigned, unpacked, walrus-bound or a `for` target over a container
    holding it, stored as an item or attribute of the name, or handed to any method
    called on it); or when it's stored into an attribute or item of a parameter, a
    global or a nonlocal (`self.r = v`, `REG[k] = v`)."""
    args = func.args
    params = {
        arg.arg
        for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
        if arg is not None
    }
    if isinstance(func, ast.Lambda):
        own: list[ast.AST] = list(ast.walk(func.body))
        seeds: list[ast.expr] = [func.body]
    else:
        own = list(_own_nodes(func))
        seeds = [
            each.value
            for each in own
            if isinstance(each, ast.Return | ast.Yield | ast.YieldFrom) and each.value is not None
        ]
    declared = {
        name for each in own if isinstance(each, ast.Global | ast.Nonlocal) for name in each.names
    }
    stored = {
        each.id for each in own if isinstance(each, ast.Name) and isinstance(each.ctx, ast.Store)
    }
    local = (stored | params) - declared

    def outside(name: str) -> bool:
        return name in params or name not in local

    flows: dict[str, list[ast.expr]] = {}
    for each in own:
        pairs: list[tuple[ast.expr, ast.expr]] = []
        if isinstance(each, ast.Assign):
            pairs = [(target, each.value) for target in each.targets]
        elif isinstance(each, ast.AnnAssign | ast.AugAssign | ast.NamedExpr):
            if each.value is not None:
                pairs = [(each.target, each.value)]
        elif isinstance(each, ast.For | ast.AsyncFor | ast.comprehension):
            pairs = [(each.target, each.iter)]  # the container: what it holds flows in
        for target, value in pairs:
            for name in {n.id for n in ast.walk(target) if isinstance(n, ast.Name)}:
                if isinstance(target, ast.Name | ast.Tuple | ast.List | ast.Starred):
                    flows.setdefault(name, []).extend(_flowing_parts(target, value, name))
            for store in [target, *getattr(target, "elts", [])]:
                if isinstance(store, ast.Attribute | ast.Subscript):
                    root = _root_name(store)
                    if root is None:
                        continue
                    if root in declared or root not in local or root in params:
                        seeds.append(value)  # stored where the caller can see it
                    else:
                        flows.setdefault(root, []).append(value)
            if isinstance(target, ast.Name) and target.id in declared:
                seeds.append(value)  # a global or nonlocal rebound
        if isinstance(each, ast.Call) and isinstance(each.func, ast.Attribute):
            root = _root_name(each.func)
            if root is not None and not outside(root):
                flows.setdefault(root, []).extend([*each.args, *(kw.value for kw in each.keywords)])
    found: set[int] = set()
    names: set[str] = set()
    while seeds:
        for part in _value_parts(seeds.pop()):
            if id(part) in found:
                continue
            found.add(id(part))
            if isinstance(part, ast.Name) and part.id in local and part.id not in names:
                names.add(part.id)
                seeds.extend(flows.get(part.id, []))
    return found


def _is_detail_body(content: ast.expr | None, scope: _Scope) -> bool:
    """`{"detail": <text>}` and nothing else, no splat."""
    return (
        isinstance(content, ast.Dict)
        and len(content.keys) == 1
        and isinstance(content.keys[0], ast.Constant)
        and content.keys[0].value == "detail"
        and _is_text(content.values[0], scope)
    )


def _is_dumped_detail_body(content: ast.expr | None, scope: _Scope) -> bool:
    """`json.dumps({"detail": <text>})`, for a plain response."""
    return (
        isinstance(content, ast.Call)
        and ast.unparse(content.func) in ("json.dumps", "dumps")
        and len(content.args) == 1
        and not content.keywords
        and _is_detail_body(content.args[0], scope)
    )


def _may_be_a_site(call: ast.Call, raised: bool, returned: bool) -> bool:
    """Whether a call to something unknown could be an HTTP exception or response:
    raised, splatted, called with a status, detail or content, given a 422, or
    returned with a positional argument whose status can't be pinned down."""
    if raised or _has_splat(call):
        return True
    if any(kw.arg in ("status_code", "detail", "content") for kw in call.keywords):
        return True
    if any(_fixed_status(arg) == 422 for arg in call.args):
        return True
    return returned and any(_fixed_status(arg) is None for arg in call.args)


def _builds_a_response(target: object, name: str) -> bool:
    """Whether a function is named or annotated as returning a response or exception.

    Its source is then read with this checker (`_library_sends_no_bad_422`), the
    app's and a library's alike.
    """
    if name.endswith(("HTTPException", *JSON_RESPONSES, *PLAIN_RESPONSES)):
        return True
    try:
        returns = typing.get_type_hints(target).get("return")
    except TypeError, NameError:
        return False
    return isinstance(returns, type) and issubclass(
        returns, (StarletteHTTPException, StarletteResponse)
    )


def _own_constructor(target: type) -> str | None:
    """The app subclass between `target` and Starlette's class that writes its own
    `__init__`: its arguments don't line up with status and detail."""
    for klass in target.__mro__:
        if klass in (StarletteHTTPException, StarletteJSONResponse, StarletteResponse):
            return None
        home = klass.__module__
        if "__init__" in vars(klass) and not home.startswith(("fastapi", "starlette")):
            return klass.__name__
    return None


def _call_kind_of_class(target: type) -> str | None:
    if issubclass(target, StarletteHTTPException | StarletteResponse) and _own_constructor(target):
        return "unresolved"
    if issubclass(target, StarletteHTTPException):
        return "exception"
    if issubclass(target, StarletteJSONResponse):
        return "json"
    if issubclass(target, StarletteResponse):
        return "plain"
    return None


_LIBRARY_READING: set[object] = set()


def _library_sends_no_bad_422(target: object) -> bool:
    """Read a library response builder's own source with this checker.

    It passes when its source is there and nothing in it can send a 422 with a
    detail that isn't a string (slowapi's rate limit handler answers 429).
    """
    if target in _LIBRARY_READING:
        return True  # already being read further up
    try:
        source = textwrap.dedent(inspect.getsource(cast("Callable[..., object]", target)))
    except OSError, TypeError:
        return False
    _LIBRARY_READING.add(target)
    try:
        _, bad = detail_violations(source, "<library>", inspect.getmodule(target))
    finally:
        _LIBRARY_READING.discard(target)
    return not bad


def _call_kind(
    call: ast.Call, scope: _Scope, raised: bool, returned: bool, leaves: bool
) -> str | None:
    """Whether a call builds an HTTP exception, a JSON response or a plain one.

    A target that resolves (on its module, or through a local import or
    assignment) is judged by what it subclasses, so an alias can't hide it and
    a pydantic `*Response` isn't mistaken for one. One that doesn't falls back
    to its suffix, and a bare name that still doesn't fit is "unresolved" when
    it's raised or called with a status, detail, content or splat: that fails.
    """
    target = scope.resolve(call.func)
    if isinstance(target, functools.partial):
        bound = target.func
        if isinstance(bound, type) and issubclass(
            bound, StarletteHTTPException | StarletteResponse
        ):
            return "unproven"  # its bound status and detail aren't in the source
        return None
    if isinstance(target, type):
        return _call_kind_of_class(target)
    name = ast.unparse(call.func).rsplit(".", 1)[-1]
    # A chain from a name nothing binds (not a local value's method, which is
    # everywhere) is judged on its evidence like a bare name.
    root = call.func
    while isinstance(root, ast.Attribute):
        root = root.value
    free = isinstance(call.func, ast.Name) or (
        isinstance(root, ast.Name)
        and scope.local(root.id) is None
        and scope.resolve(root) is UNRESOLVED
    )
    # A local value's method (`self.error(...)`) can't be resolved either. It's
    # everywhere, so it's a site only when it's raised, given a status keyword or a
    # literal 422, or returned with a detail or content.
    local_chain = not free and isinstance(call.func, ast.Attribute)
    if local_chain and target is UNRESOLVED and _raised_or_422(call, raised, leaves, scope):
        return "unresolved"
    # Ruling 6: a result that leaves any way counts when the call's own arguments
    # mention `detail`; else only the call that is the return value does.
    returned = returned or (leaves and _arguments_mention_detail(call, scope))
    shape = (call, name, raised, returned, free)
    if isinstance(target, _Either):
        kinds = {_call_kind_of(option, *shape) for option in _options(target)}
        return None if kinds == {None} else "unresolved"  # one of the names it could be
    return _call_kind_of(target, *shape)


def _options(target: _Either) -> Iterator[object]:
    """Every object a (nested) conditional alias can name."""
    for option in target.options:
        if isinstance(option, _Either):
            yield from _options(option)
        else:
            yield option


def _raised_or_422(call: ast.Call, raised: bool, returned: bool, scope: _Scope) -> bool:
    """Whether a call on a local value looks like it sends a 422: raised, given a
    status keyword or a literal 422, or its result leaves the function with a detail
    (as a keyword or content, a literal mapping with a `detail` key, or any argument
    that isn't a literal, positional, keyword or splat, in a function that mentions
    `detail` at all)."""
    if raised:
        return True
    if any(kw.arg == "status_code" for kw in call.keywords):
        return True
    if returned and any(kw.arg in ("detail", "content") for kw in call.keywords):
        return True
    values = [*call.args, *(kw.value for kw in call.keywords)]
    if returned and any(_detail_literal(value) for value in values):
        return True
    if returned and any(not _literal(value) for value in values) and _mentions_detail_at(scope):
        return True
    return any(_fixed_status(arg) == 422 for arg in call.args)


def _literal(node: ast.expr) -> bool:
    try:
        ast.literal_eval(node)
    except ValueError, TypeError, SyntaxError, MemoryError, RecursionError:
        return False
    return True


def _detail_literal(node: ast.expr) -> bool:
    return isinstance(node, ast.Dict) and any(
        isinstance(key, ast.Constant) and key.value == "detail" for key in node.keys
    )


def _module_assigns(tree: ast.Module) -> dict[str, list[ast.stmt]]:
    """A module's top-level statements that bind, store into or mutate each name: an
    assignment to it or into it, a call on it, a def, a class or an import."""
    found: dict[str, list[ast.stmt]] = {}
    for statement in tree.body:
        names: set[str] = set()
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(statement.name)
        elif isinstance(statement, ast.Import | ast.ImportFrom):
            names.update(alias.asname or alias.name.split(".")[0] for alias in statement.names)
        else:
            for node in ast.walk(statement):
                root = node
                if isinstance(node, ast.Call):
                    root = node.func  # `NAME.update(...)`: mutated by a method
                while isinstance(root, ast.Attribute | ast.Subscript):
                    root = root.value
                stored = isinstance(getattr(node, "ctx", None), ast.Store | ast.Del)
                if isinstance(root, ast.Name) and (stored or isinstance(node, ast.Call)):
                    names.add(root.id)
        for name in names:
            found.setdefault(name, []).append(statement)
    return found


_MODULE_FACTS: dict[str, tuple[ast.Module, dict[str, list[ast.stmt]]] | None] = {}


def _module_facts(module: ModuleType) -> tuple[ast.Module, dict[str, list[ast.stmt]]] | None:
    """An app module's parsed source and its top-level bindings, or None without source."""
    name = module.__name__
    if name not in _MODULE_FACTS:
        try:
            tree = ast.parse(inspect.getsource(module))
        except OSError, TypeError, SyntaxError:
            _MODULE_FACTS[name] = None
        else:
            _MODULE_FACTS[name] = (tree, _module_assigns(tree))
    return _MODULE_FACTS[name]


def _class_mentions_detail(klass: ast.ClassDef, scope: _Scope) -> bool:
    """A class body (its methods aside: a helper is judged where it builds a mapping)
    that mentions `detail`, or a field named `detail`, which a dump makes a key."""
    for statement in klass.body:
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        targets = (
            statement.targets
            if isinstance(statement, ast.Assign)
            else [statement.target]
            if isinstance(statement, ast.AnnAssign)
            else []
        )
        if any(isinstance(t, ast.Name) and t.id == "detail" for t in targets):
            return True
        if _mentions_detail(statement, scope):
            return True
    return False


def _defined_with_detail(
    name: str,
    bindings: dict[str, list[ast.stmt]],
    scope: _Scope,
    seen: set[tuple[str, str]],
) -> bool:
    """Whether the module statements that define `name` mention `detail`, following an
    import into the app module it comes from. A function is judged where it's
    written (B2), so its own body doesn't count here."""
    for statement in bindings.get(name, []):
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if isinstance(statement, ast.ClassDef):
            if _class_mentions_detail(statement, scope):
                return True
            continue
        if isinstance(statement, ast.ImportFrom) and statement.module and not statement.level:
            alias = next(a for a in statement.names if (a.asname or a.name) == name)
            if _app_definition_mentions(statement.module, alias.name, scope, seen):
                return True
            continue
        if isinstance(statement, ast.Import):
            continue  # a module itself: what's read off it is followed as an attribute
        if _mentions_detail(statement, scope):
            return True
    return False


def _app_definition_mentions(
    module_name: str, name: str, scope: _Scope, seen: set[tuple[str, str]]
) -> bool:
    """`name` as an app module defines it (through its own imports too); a library's
    or a test's by what it holds."""
    if (module_name, name) in seen:
        return False
    seen.add((module_name, name))
    try:
        module = importlib.import_module(module_name)
    except ImportError:
        return False
    facts = _module_facts(module) if module_name.startswith("app") else None
    if facts is None:
        return _value_mentions_detail(getattr(module, name, None))
    return _defined_with_detail(name, facts[1], scope, seen)


def _object_mentions_detail(found: object, scope: _Scope, seen: set[tuple[str, str]]) -> bool:
    """What a resolved name or chain holds: a class by its body, data by its contents."""
    if isinstance(found, type):
        try:
            tree = ast.parse(textwrap.dedent(inspect.getsource(found)))
        except OSError, TypeError, SyntaxError:
            return False
        head = tree.body[0] if tree.body else None
        return isinstance(head, ast.ClassDef) and _class_mentions_detail(head, scope)
    return _value_mentions_detail(found)


def _chain(node: ast.expr) -> tuple[str, tuple[str, ...]] | None:
    """`a.b.c` as its root name and the attributes read off it."""
    attrs: list[str] = []
    while isinstance(node, ast.Attribute):
        attrs.insert(0, node.attr)
        node = node.value
    return (node.id, tuple(attrs)) if isinstance(node, ast.Name) else None


def _http_exception(call: ast.Call, scope: _Scope) -> bool:
    target = scope.resolve(call.func)
    options = list(_options(target)) if isinstance(target, _Either) else [target]
    if any(isinstance(o, type) and issubclass(o, StarletteHTTPException) for o in options):
        return True
    return target is UNRESOLVED and ast.unparse(call.func).endswith("HTTPException")


def _mentions_detail(node: ast.AST, scope: _Scope) -> bool:
    """`"detail"` written as a string, or a `detail=` keyword on anything but an HTTP
    exception, anywhere in `node`."""
    for each in ast.walk(node):
        if isinstance(each, ast.Constant) and each.value == "detail":
            return True
        if isinstance(each, ast.Call) and any(kw.arg == "detail" for kw in each.keywords):
            if not _http_exception(each, scope):
                return True
    return False


#: Collections that only hold characters, bytes or ints: nothing to look into.
_FLAT = (str, bytes, bytearray, memoryview, range)


def _value_mentions_detail(value: object) -> bool:
    """A value with no source to read (an import, a module built in a test) that holds
    the string `"detail"` anywhere in its data: any mapping's keys and values, any
    collection's items, an object's `vars()` and slots, each visited once (by id), at
    any depth. An iterator can't be looked into without using it up, so it counts."""
    seen: set[int] = set()
    todo: list[object] = [value]
    while todo:
        each = todo.pop()
        if id(each) in seen:
            continue
        seen.add(id(each))
        if isinstance(each, str):
            if each == "detail":
                return True
            continue
        if isinstance(each, _FLAT) or isinstance(each, ModuleType | type) or callable(each):
            continue  # flat data, or code: a module, a class or a function has source
        if isinstance(each, collections.abc.Iterator):
            return True
        todo.extend(_held_values(each))
    return False


def _held_values(value: object) -> list[object]:
    """What a value holds: a mapping's keys and values, a collection's items, the
    attributes in its `vars()` and its slots."""
    held: list[object] = []
    if isinstance(value, collections.abc.Mapping):
        mapping = cast("collections.abc.Mapping[object, object]", value)
        held.extend([*mapping.keys(), *mapping.values()])
    elif isinstance(value, collections.abc.Collection) and not isinstance(value, _FLAT):
        held.extend(cast("collections.abc.Collection[object]", value))
    held.extend(getattr(value, "__dict__", {}).values())
    for klass in type(value).__mro__:
        slots = vars(klass).get("__slots__", ())
        for slot in [slots] if isinstance(slots, str) else slots:
            if slot not in ("__dict__", "__weakref__") and hasattr(value, slot):
                held.append(getattr(value, slot))
    return held


def _mentions_detail_at(scope: _Scope) -> bool:
    """Whether the function a call sits in mentions `detail`: anywhere in its whole def
    (defaults, decorators, nested functions and lambdas too) or in the whole body of
    an enclosing function, or in the definition of a name or chain it reads: the
    module statements that bind, store into or mutate it (through an import into
    the app module that defines it), or a class's body."""
    if not scope.frames:
        return False
    if any(_mentions_detail(frame.node, scope) for frame in scope.frames):
        return True
    return _outside_reads_mention_detail(scope.frames[-1].node, scope)


def _reads(node: ast.AST) -> set[tuple[str, tuple[str, ...]]]:
    """Every name and attribute chain `node` reads."""
    return {
        chain
        for each in ast.walk(node)
        if isinstance(each, ast.Name | ast.Attribute) and isinstance(each.ctx, ast.Load)
        if (chain := _chain(each)) is not None
    }


def _arguments_mention_detail(call: ast.Call, scope: _Scope) -> bool:
    """Ruling 6: whether a call's own arguments mention `detail`, in what they spell or
    in the definitions of the names they read: a local's binding statements (followed
    the same way), a module binding through imports, or a class body."""
    values: list[ast.AST] = [*call.args, *(kw.value for kw in call.keywords)]
    followed: set[str] = set()
    while values:
        value = values.pop()
        if _mentions_detail(value, scope) or _outside_reads_mention_detail(value, scope):
            return True
        for root, _ in sorted(_reads(value)):
            found = scope.local(root)
            if found is None or root in followed:
                continue
            followed.add(root)
            parents = {
                id(child): node
                for node in ast.walk(found[1].frames[-1].node)
                for child in ast.iter_child_nodes(node)
            }
            for how in found[0]:
                statement: ast.AST | None = how
                while statement is not None and not isinstance(statement, ast.stmt):
                    statement = parents.get(id(statement))
                if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    continue  # a helper or a class is judged where it builds a mapping (B2)
                if isinstance(statement, ast.stmt) and statement is not found[1].frames[-1].node:
                    values.append(statement)
    return False


def _outside_reads_mention_detail(node: ast.AST, scope: _Scope) -> bool:
    """Whether the definitions of the names and chains `node` reads from outside the
    function mention `detail`: the module statements that bind, store into or mutate
    them (through an import into the app module that defines them), or a class body."""
    seen: set[tuple[str, str]] = set()
    chains = _reads(node)
    roots = sorted({root for root, _ in chains})
    for root in roots:
        if scope.local(root) is not None:
            continue  # a local is defined in the functions checked above
        if root in scope.assigns:
            if _defined_with_detail(root, scope.assigns, scope, seen):
                return True
        elif _object_mentions_detail(scope.resolve(ast.Name(id=root, ctx=ast.Load())), scope, seen):
            return True
    for root, attrs in sorted(chains):
        if not attrs or scope.local(root) is not None:
            continue
        found = scope.resolve(ast.Name(id=root, ctx=ast.Load()))
        for attr in attrs:
            if isinstance(found, ModuleType) and _module_facts(found) is not None:
                if _app_definition_mentions(found.__name__, attr, scope, seen):
                    return True
            elif isinstance(found, type):
                break  # a class: its body was read with the root (or the chain before it)
            found = getattr(found, attr, None)
            if _object_mentions_detail(found, scope, seen):
                return True
    return False


def _call_kind_of(
    target: object, call: ast.Call, name: str, raised: bool, returned: bool, free: bool
) -> str | None:
    """`_call_kind` for one resolved target, or UNRESOLVED judged by the call's shape."""
    if isinstance(target, type):
        return _call_kind_of_class(target)
    if target is not UNRESOLVED:
        # A library function that builds a response or exception is read like app
        # code; one with no source to read fails.
        if (
            _builds_a_response(target, name)
            and _may_be_a_site(call, raised, returned)
            and not _library_sends_no_bad_422(target)
        ):
            return "unproven"
        return None
    if name.endswith("HTTPException"):
        return "exception"
    if name.endswith(tuple(JSON_RESPONSES)):
        return "json"
    if name == "Response" or name.endswith(tuple(PLAIN_RESPONSES - {"Response"})):
        return "plain"
    if free and _may_be_a_site(call, raised, returned):
        return "unresolved"
    return None


def _why_not_text(detail: ast.expr, scope: _Scope) -> str:
    """The detail as written, naming a bare name the checker couldn't resolve."""
    text = ast.unparse(detail)
    if isinstance(detail, ast.Name) and scope.assigned(detail.id) is None:
        if scope.resolve(detail) is UNRESOLVED:
            return f"{text}: can't resolve {detail.id}"
    return text


def detail_violations(source: str, path: str, module: ModuleType | None) -> tuple[int, list[str]]:
    """The 422 sites in `source` and the ones whose detail might not be a str.

    A site is any HTTPException or response whose status is 422 or can't be
    pinned to another code, every call to a status pass-through helper, and
    every bare name it can't resolve that's raised or called like a response.
    """
    tree = ast.parse(source)
    calls = _Calls(module, _module_assigns(tree), _registered_statuses(tree))
    calls.visit(tree)
    passthrough_bodies = {(home, name) for name, (home, *_) in STATUS_PASSTHROUGH.items()}
    checked, bad = 0, []
    for owner, node, scope, raised, returned, leaves, pin in calls.found:
        if (path, owner) in ENVELOPE_SITES | passthrough_bodies:
            continue
        # A pinned handler hands its exception only to calls whose result leaves (else
        # `_exception_only_read` voids the pin), so such a call's status is a pinned one.
        if pin is not None and _takes_the_exceptions_status(node, pin):
            continue
        func = ast.unparse(node.func)
        name = func.rsplit(".", 1)[-1]
        kind = _call_kind(node, scope, raised, returned, leaves)
        where = f"{path}:{node.lineno}"
        if name in EXCEPTION_HELPERS:
            checked += 1
            continue
        if name in STATUS_PASSTHROUGH:
            _, keyword, position, default = STATUS_PASSTHROUGH[name]
            checked += 1
            if _has_splat(node) or _maybe_422(_arg(node, keyword, position), default):
                bad.append(f"{where} {func} may pass a 422 on")
        elif kind == "unresolved":
            checked += 1
            bad.append(f"{where} can't resolve {func}, so it might send a 422")
        elif kind == "unproven":
            checked += 1
            bad.append(f"{where} {func} builds a response whose status or detail can't be proven")
        elif kind == "exception":
            if _has_splat(node):
                checked += 1
                bad.append(f"{where} {ast.unparse(node)}: a splat hides the detail")
                continue
            if not _maybe_422(_arg(node, "status_code", 0), 0):
                continue
            checked += 1
            detail = _arg(node, "detail", 1)
            if detail is not None and not _is_text(detail, scope):
                bad.append(f"{where} detail={_why_not_text(detail, scope)}")
        elif kind in ("json", "plain"):
            if _has_splat(node):
                checked += 1
                bad.append(f"{where} {ast.unparse(node)}: a splat hides the body")
                continue
            if not _maybe_422(_arg(node, "status_code", 1), 200):
                continue
            checked += 1
            content = _arg(node, "content", 0)
            fits = _is_detail_body if kind == "json" else _is_dumped_detail_body
            if not fits(content, scope):
                bad.append(f"{where} content={ast.unparse(content) if content else None}")
    return checked, bad


def test_every_422_detail_the_app_sends_is_a_string() -> None:
    backend = Path(__file__).resolve().parents[3]
    checked, bad = 0, []
    for file in sorted((backend / "app").rglob("*.py")):
        source = file.read_text(encoding="utf-8")
        if not any(word in source for word in ("422", "HTTPException", "Response")):
            continue
        relative = file.relative_to(backend).as_posix()
        name = relative.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
        found, problems = detail_violations(source, relative, importlib.import_module(name))
        checked += found
        bad += problems
    assert bad == []
    # Not vacuous: there are about 65 of them today.
    assert checked > 40


@pytest.mark.parametrize(
    "source",
    [
        "raise HTTPException(422, detail={'code': 1})",
        "raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=[1])",
        "raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=errors)",
        "raise HTTPException(status_code=code, detail={'x': 1})",
        "raise HTTPException(422, {'code': 1})",
        "return JSONResponse(status_code=422, content={'detail': ['x']})",
        "return JSONResponse({'error': True}, status.HTTP_422_UNPROCESSABLE_CONTENT)",
        # A status we can't pin down might be a 422.
        "return JSONResponse(status_code=code, content={'error': True})",
        "raise HTTPException(status_code=status.HTTP_499_MADE_UP, detail={'x': 1})",
        "return SecureErrorResponse.generic_error(status_code=code, message='x')",
        "return SecureErrorResponse.generic_error(422, 'x')",
        # A splat could carry anything.
        "return JSONResponse(status_code=422, content={'detail': 'x', **extra})",
        "raise HTTPException(**kw)",
        "return JSONResponse(*args)",
        # A plain response has to spell out the JSON.
        "return Response(status_code=422, content='nope')",
        "return Response(content=json.dumps({'detail': ['x']}), status_code=422)",
        # Starlette's own exception, and an aliased response class.
        "raise StarletteHTTPException(422, {'a': 1})",
        "raise exceptions.HTTPException(status_code=422, detail=[1])",
        "return StarletteJSONResponse(status_code=422, content={'detail': [1]})",
    ],
)
def test_the_detail_check_catches_a_planted_structured_detail(source: str) -> None:
    checked, bad = detail_violations(f"def f():\n    {source}\n", "planted.py", None)
    assert checked == 1
    assert len(bad) == 1


@pytest.mark.parametrize(
    ("source", "sites"),
    [
        ("raise HTTPException(422, detail=f'no {thing}')", 1),
        ("return Response(content=json.dumps({'detail': 'no'}), status_code=422)", 1),
        ("return SecureErrorResponse.generic_error(status.HTTP_500_INTERNAL_SERVER_ERROR)", 1),
        ("return SecureErrorResponse.generic_error(message='x')", 1),
        ("return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={'x': 1})", 0),
        ("return Response(status_code=204)", 0),
        ("return JSONResponse({'ok': True})", 0),
    ],
)
def test_the_detail_check_passes_a_string_detail_or_another_status(source: str, sites: int) -> None:
    assert detail_violations(f"def f():\n    {source}\n", "planted.py", None) == (sites, [])


def test_the_detail_check_sees_a_response_class_under_another_name() -> None:
    """An alias is resolved on its module, so its name doesn't matter."""
    module = ModuleType("planted")
    vars(module).update(Plain=StarletteResponse, Raise=StarletteHTTPException)
    source = (
        "def f():\n"
        "    return Plain(status_code=422, content='x')\n"
        "def g():\n"
        "    raise Raise(422, {'a': 1})\n"
    )
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 2
    assert len(bad) == 2


def test_the_detail_check_leaves_a_model_named_like_a_response_alone() -> None:
    """A pydantic `*Response` built from a splat isn't an HTTP response."""
    module = ModuleType("planted")
    vars(module).update(StatusResponse=type("StatusResponse", (), {}))
    source = "def f():\n    return StatusResponse(**status)\n"
    assert detail_violations(source, "planted.py", module) == (0, [])


def test_the_detail_check_names_a_detail_alias_it_cannot_resolve() -> None:
    """A detail that's a name found nowhere fails, and says which name."""
    module = ModuleType("planted")
    source = "def f():\n    raise HTTPException(422, detail=SOME_ALIAS)\n"
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 1
    assert bad == ["planted.py:2 detail=SOME_ALIAS: can't resolve SOME_ALIAS"]


@pytest.mark.parametrize(
    "source",
    [
        # Under a name nothing resolves, called like a response or raised.
        "return StarletteResponse(status_code=422, content='x')",
        "return Problem({'detail': [1]}, 422)",
        "raise Boom(code, {'a': 1})",
        "return Reply(**body)",
        # A parameter can be anything.
        "def g(make):\n        raise make(payload)",
        # Bound twice, so it can't be pinned to either.
        "Boom = HTTPException\n    Boom = Other\n    raise Boom(422, {'a': 1})",
    ],
)
def test_the_detail_check_fails_a_bare_name_it_cannot_resolve(source: str) -> None:
    checked, bad = detail_violations(f"def f():\n    {source}\n", "planted.py", None)
    assert checked == 1
    assert len(bad) == 1
    assert "can't resolve" in bad[0]


@pytest.mark.parametrize(
    "source",
    [
        "Boom = HTTPException\n    raise Boom(code, {'a': 1})",
        "from starlette.exceptions import HTTPException as Boom\n    raise Boom(422, [1])",
        "import starlette.responses as r\n    return r.JSONResponse({'detail': [1]}, 422)",
        "def g():\n        Plain = Response\n        return Plain(status_code=422, content='x')",
    ],
)
def test_the_detail_check_follows_a_local_import_or_assignment(source: str) -> None:
    """A function-local alias is followed to the class it names, so it's checked."""
    module = ModuleType("planted")
    vars(module).update(HTTPException=StarletteHTTPException, Response=StarletteResponse)
    checked, bad = detail_violations(f"def f():\n    {source}\n", "planted.py", module)
    assert checked == 1
    assert len(bad) == 1
    assert "can't resolve" not in bad[0]


def test_the_detail_check_reads_a_detail_assigned_in_the_function() -> None:
    """A detail built in a local variable is read from its assignment."""
    module = ModuleType("planted")
    source = (
        "def f(thing):\n"
        "    message = f'no {thing}'\n"
        "    raise HTTPException(422, detail=message)\n"
        "def g(thing):\n"
        "    message = {'thing': thing}\n"
        "    raise HTTPException(422, detail=message)\n"
    )
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 2
    assert bad == ["planted.py:6 detail=message"]


def test_the_detail_check_fails_a_library_function_that_builds_a_response() -> None:
    """A function from outside the app can't be read, so one that builds a response fails."""

    def make(content: object, status_code: int) -> StarletteJSONResponse:
        return StarletteJSONResponse(content, status_code)

    module = ModuleType("planted")
    vars(module).update(make=make, JSONResponse=make)
    source = (
        "def f():\n"
        "    return JSONResponse({'detail': [1]}, status_code=422)\n"
        "def g():\n"
        "    return make({'detail': [1]}, 422)\n"
    )
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 2
    assert len(bad) == 2


@pytest.mark.parametrize(
    "source",
    [
        # Unknown calls that look nothing like a response stay out of it.
        "def g(callback):\n        callback(1)",
        "def g():\n        return 1\n    return g()",
        "raise ValueError('x')",
        "from app.utils.error_handlers import SecureErrorResponse\n    return SecureErrorResponse",
    ],
)
def test_the_detail_check_leaves_an_unknown_call_that_is_not_a_site_alone(source: str) -> None:
    assert detail_violations(f"def f():\n    {source}\n", "planted.py", None) == (0, [])


def _harmless_helper(value: object) -> object:
    return value


class _Harmless:
    """A module-level name a local binding shadows: not a response, so if the
    checker read the module's instead of the local one, the site would pass."""


def _shadowing_module() -> ModuleType:
    module = ModuleType("planted")
    vars(module).update(
        HTTPException=StarletteHTTPException,
        JSONResponse=StarletteJSONResponse,
        **dict.fromkeys(("make", "Boom", "item", "err", "G", "cap", "Inner", "R"), _Harmless),
    )
    return module


@pytest.mark.parametrize(
    "source",
    [
        # Each local binding hides the module's harmless name, so only reading
        # the local one (and failing it) catches the site.
        pytest.param("def g(make):\n        raise make(payload)", id="a parameter"),
        pytest.param(
            "Boom = _Harmless\n    Boom = HTTPException\n    raise Boom(422, {'a': 1})",
            id="a name bound twice",
        ),
        pytest.param(
            "for item in things:\n        raise item(422, {'a': 1})", id="a loop variable"
        ),
        pytest.param(
            "try:\n        pass\n    except Exception as err:\n        raise err(422, {'a': 1})",
            id="an except name",
        ),
        pytest.param("global G\n    raise G(422, {'a': 1})", id="a global"),
        pytest.param(
            "match thing:\n        case cap:\n            raise cap(422, {'a': 1})",
            id="a match capture",
        ),
        pytest.param(
            "class Inner(HTTPException):\n        pass\n    raise Inner(422, {'a': 1})",
            id="a nested class",
        ),
        pytest.param(
            "f = lambda make: make(status_code=422, content='x')", id="a lambda parameter"
        ),
        pytest.param(
            "from no_such_module import thing as Boom\n    raise Boom(422, {'a': 1})",
            id="a failed local import",
        ),
    ],
)
def test_a_local_binding_hides_the_module_name(source: str) -> None:
    checked, bad = detail_violations(f"def f():\n    {source}\n", "planted.py", _shadowing_module())
    assert checked == 1
    assert len(bad) == 1
    assert "can't resolve" in bad[0]


def test_an_outer_alias_is_read_in_its_own_function() -> None:
    """`R = JSONResponse` in the outer function means the module's class, whatever the
    inner function calls JSONResponse."""
    source = (
        "def f():\n"
        "    make = JSONResponse\n"
        "    def g():\n"
        "        JSONResponse = dict\n"
        "        return make(status_code=422, content={'detail': [1]})\n"
    )
    checked, bad = detail_violations(source, "planted.py", _shadowing_module())
    assert checked == 1
    assert bad == ["planted.py:5 content={'detail': [1]}"]


def test_an_outer_alias_reaches_an_inner_function() -> None:
    source = "def f():\n    make = HTTPException\n    def g():\n        raise make(422, [1])\n"
    assert detail_violations(source, "planted.py", _shadowing_module()) == (
        1,
        ["planted.py:4 detail=[1]"],
    )


class _Unprocessable(StarletteHTTPException):
    def __init__(self, detail: object) -> None:
        super().__init__(422, cast("str", detail))


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("return make({'detail': [1]}, status)", id="a returned bare call"),
        pytest.param("return Reply(body, code)", id="a variable status"),
        pytest.param("return nothere.Problem({'detail': [1]}, 422)", id="an unresolved chain"),
        pytest.param("raise PartialBoom(detail={'a': 1})", id="a partial exception"),
        pytest.param("return PartialJson({'detail': [1]})", id="a partial response"),
        pytest.param("raise Unprocessable({'a': 1})", id="a subclass with its own init"),
        pytest.param("handler = helper if x else Reply\n    return handler(a, b)", id="either"),
        # Not raised or returned: the call's own arguments say it's a response.
        pytest.param("Reply(detail=[1])", id="a detail keyword"),
        pytest.param("Reply(content=[1])", id="a content keyword"),
        pytest.param("Reply(status_code=422)", id="a status keyword"),
        pytest.param("Reply({'x': 1}, 422)", id="a positional 422"),
    ],
)
def test_a_site_the_checker_cant_read_fails(source: str) -> None:
    module = ModuleType("planted")
    vars(module).update(
        PartialBoom=functools.partial(StarletteHTTPException, 422),
        PartialJson=functools.partial(StarletteJSONResponse, status_code=422),
        Unprocessable=_Unprocessable,
        helper=_harmless_helper,
    )
    checked, bad = detail_violations(f"def f():\n    {source}\n", "planted.py", module)
    assert checked == 1
    assert len(bad) == 1


def _library_429(request: object) -> StarletteJSONResponse:
    return StarletteJSONResponse({"error": "slow down"}, status_code=429)


def _library_422(request: object) -> StarletteJSONResponse:
    return StarletteJSONResponse({"detail": [1]}, status_code=422)


def test_a_library_response_builder_is_read_like_app_code() -> None:
    """slowapi's rate limit handler answers 429, which its own source shows."""
    module = ModuleType("planted")
    vars(module).update(handler_429=_library_429, handler_422=_library_422, unsourced=print)
    vars(module)["unsourced_JSONResponse"] = print
    source = (
        "def f(request):\n"
        "    return handler_429(request)\n"
        "def g(request):\n"
        "    return handler_422(request)\n"
        "def h(request):\n"
        "    return unsourced_JSONResponse(request)\n"
    )
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 2
    assert [line.split(" ")[0] for line in bad] == ["planted.py:4", "planted.py:6"]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("return callback(value)", id="a returned call on two app functions"),
        pytest.param("return 1 if x else helper(value)", id="a constant"),
        pytest.param(
            "def inner(v):\n        return v\n    return inner(value)", id="a local function"
        ),
        pytest.param("callback(value)", id="not returned"),
    ],
)
def test_the_new_rules_leave_a_plain_call_alone(source: str) -> None:
    module = ModuleType("planted")
    vars(module).update(helper=_harmless_helper)
    prefix = "callback = helper if x else helper\n    " if "callback" in source else ""
    assert detail_violations(f"def f(value):\n    {prefix}{source}\n", "planted.py", module) == (
        0,
        [],
    )


def test_a_nested_conditional_alias_is_judged_on_every_arm() -> None:
    """`dict if a else (JSONResponse if b else dict)`: the inner arm builds a response."""
    module = ModuleType("planted")
    vars(module).update(JSONResponse=StarletteJSONResponse)
    source = (
        "def f(a, b):\n"
        "    make = dict if a else (JSONResponse if b else dict)\n"
        "    return make({'detail': [1]}, status_code=422)\n"
    )
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 1
    assert bad == ["planted.py:3 can't resolve make, so it might send a 422"]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("raise self.error(code, {'a': 1})", id="raised"),
        pytest.param("return self.reply(payload, status_code=code)", id="a status keyword"),
        pytest.param("return self.reply(payload, 422)", id="a literal 422"),
        pytest.param("return self.reply(detail=[1])", id="returned with a detail"),
        pytest.param("return self.reply(content={'detail': [1]})", id="returned with content"),
        pytest.param("return responder.reply({'detail': [1]}, status)", id="a detail dict, status"),
        pytest.param(
            "body = {'detail': [1]}\n    return responder.reply(body, status)",
            id="an aliased detail dict",
        ),
        pytest.param("return responder.reply(ERRORS, status)", id="a module-level detail dict"),
        pytest.param("return responder.reply(dict(detail=[1]), status)", id="dict(detail=...)"),
        pytest.param(
            "body = dict(detail=[1])\n    return responder.reply(body, status)",
            id="an aliased dict(detail=...)",
        ),
        pytest.param(
            "body = {}\n    body['detail'] = [1]\n    return responder.reply(body, status)",
            id="a detail key given after",
        ),
        pytest.param(
            "body = {}\n    alias = body\n    alias['detail'] = [1]\n"
            "    return responder.reply(body, status)",
            id="a detail key given through an alias",
        ),
        pytest.param(
            "body = {}\n    body.update(detail=[1])\n    return responder.reply(body, status)",
            id="update(detail=...)",
        ),
        pytest.param(
            "body = {}\n    body.update({'detail': [1]})\n    return responder.reply(body, status)",
            id="update({'detail': ...})",
        ),
        pytest.param(
            "body = {}\n    body.setdefault('detail', [1])\n    return responder.reply(body, status)",
            id="setdefault('detail', ...)",
        ),
        pytest.param(
            "body = {}\n    alias = body\n    body['detail'] = [1]\n"
            "    return responder.reply(alias, status)",
            id="written on the original, returned through the alias",
        ),
        pytest.param(
            "body = {}\n    alias = None\n    alias = body\n    body['detail'] = [1]\n"
            "    return responder.reply(alias, status)",
            id="an alias bound twice, written on the original",
        ),
        pytest.param(
            "body = {}\n    first = body\n    second = first\n    second['detail'] = [1]\n"
            "    return responder.reply(body, status)",
            id="written through an alias of an alias",
        ),
    ],
)
def test_a_local_values_method_that_looks_like_a_422_fails(source: str) -> None:
    module = ModuleType("planted")
    vars(module).update(ERRORS={"detail": [1]})
    checked, bad = detail_violations(
        f"def f(self, code, responder, status, payload):\n    {source}\n", "planted.py", module
    )
    assert checked == 1
    assert len(bad) == 1
    assert "can't resolve self." in bad[0] or "can't resolve responder." in bad[0]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("self.client.post(url, content=body)", id="content, not returned"),
        pytest.param("response = self.client.post(url, detail=body)", id="detail, assigned"),
        pytest.param("return self.helper(value, code)", id="a variable argument"),
        pytest.param("return self.helper({'error': 1}, code)", id="a dict without a detail"),
        pytest.param(
            "payload = {'detail': [1]}\n    self.reply(payload, code)",
            id="a detail dict, not returned",
        ),
        pytest.param("return self.query(*conditions)", id="a splat"),
        pytest.param("return self.reply(OTHER, code)", id="a module dict without a detail"),
        pytest.param("return self.reply(dict(error=1), code)", id="dict() without a detail"),
        pytest.param(
            "payload = {}\n    payload['error'] = 1\n    return self.reply(payload, code)",
            id="a key that isn't detail, given after",
        ),
        pytest.param(
            "payload = {}\n    payload.update(error=1)\n    return self.reply(payload, code)",
            id="update(error=...)",
        ),
        pytest.param(
            "payload = {}\n    payload.update({'error': 1})\n    return self.reply(payload, code)",
            id="update({'error': ...})",
        ),
        pytest.param(
            "payload = {}\n    payload.setdefault('error', 1)\n    return self.reply(payload, code)",
            id="setdefault('error', ...)",
        ),
        pytest.param(
            "payload = {}\n    other = payload\n    other['error'] = 1\n"
            "    return self.reply(payload, code)",
            id="another key through an alias",
        ),
    ],
)
def test_a_local_values_ordinary_method_is_left_alone(source: str) -> None:
    module = ModuleType("planted")
    vars(module).update(OTHER={"error": 1})
    assert detail_violations(
        f"def f(self, url, body, value, code, conditions):\n    {source}\n", "planted.py", module
    ) == (0, [])


def test_a_detail_keyword_on_any_helper_is_a_mention() -> None:
    """Fix 7: a `detail=` keyword counts on anything but an HTTP exception, even a
    helper the module calls `dict`."""
    module = ModuleType("planted")
    vars(module).update(dict=_harmless_helper)
    source = "def f(self, code):\n    return self.reply(dict(detail=[1]), code)\n"
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 1
    assert "can't resolve self.reply" in bad[0]


def test_a_detail_keyword_on_an_http_exception_is_not_a_mention() -> None:
    """The keyword on an HTTP exception is that exception's own detail, checked as one."""
    module = ModuleType("planted")
    vars(module).update(HTTPException=StarletteHTTPException)
    source = (
        "def f(self, value, code):\n"
        "    if not value:\n"
        "        raise HTTPException(status_code=404, detail='Not found')\n"
        "    return self.reply(value, code)\n"
    )
    assert detail_violations(source, "planted.py", module) == (0, [])


# Fix 6 listed every way to build, write or tie a mapping with a `detail` key; fix 7
# makes the rule blind to the form: a returned local value's method with an argument
# that isn't a literal is a site in any function that mentions `detail` (see
# `_mentions_detail_at`). Each form stays pinned as a site, and again with `error` in
# place of `detail` as a guard.

#: (form, source) for each way a returned argument can carry a `detail` key.
_DETAIL_FORMS: list[tuple[str, str]] = [
    # Building a mapping with the key
    (
        "b2 a literal with a splat beside",
        "body = {**payload, 'detail': [1]}\n    return responder.reply(body, status)",
    ),
    ("b4 dict of a literal", "return responder.reply(dict({'detail': [1]}), status)"),
    (
        "b5 dict of pairs",
        "body = dict([('detail', [1])])\n    return responder.reply(body, status)",
    ),
    ("b6 dict of a splat", "return responder.reply(dict(**{'detail': [1]}), status)"),
    (
        "b7 dict.fromkeys",
        "body = dict.fromkeys(['detail'], [1])\n    return responder.reply(body, status)",
    ),
    (
        "b8 a comprehension",
        "body = {'detail': v for v in [1]}\n    return responder.reply(body, status)",
    ),
    (
        "b9 an or of mappings",
        "body = payload | {'detail': [1]}\n    return responder.reply(body, status)",
    ),
    (
        "b10 a conditional",
        "body = {'detail': [1]} if code else {}\n    return responder.reply(body, status)",
    ),
    ("b10 an and", "body = code and {'detail': [1]}\n    return responder.reply(body, status)"),
    (
        "b11 a walrus",
        "if (body := {'detail': [1]}):\n        pass\n    return responder.reply(body, status)",
    ),
    ("b12 annotated", "body: dict = {'detail': [1]}\n    return responder.reply(body, status)"),
    (
        "b13 tuple unpacking",
        "body, other = {'detail': [1]}, {}\n    return responder.reply(body, status)",
    ),
    ("b14 chained", "body = other = {'detail': [1]}\n    return responder.reply(body, status)"),
    (
        "b15 a key through a constant",
        "body = {DETAIL: [1]}\n    return responder.reply(body, status)",
    ),
    (
        "b16 a dict subclass",
        "body = OrderedDict(detail=[1])\n    return responder.reply(body, status)",
    ),
    (
        "b16 either of two dict types",
        "make = OrderedDict if code else dict\n    body = make(detail=[1])\n    return responder.reply(body, status)",
    ),
    (
        "b17 a module mapping's copy",
        "body = ERRORS.copy()\n    return responder.reply(body, status)",
    ),
    (
        "b17 copy.copy of a module mapping",
        "body = copy.copy(ERRORS)\n    return responder.reply(body, status)",
    ),
    ("b17 a module mapping copied in place", "return responder.reply(ERRORS.copy(), status)"),
    (
        "b17 a module mapping through an attribute",
        "return responder.reply(DETAILS_NS.ERRORS, status)",
    ),
    (
        "b15 a key through a local",
        "name = 'detail'\n    body = {name: [1]}\n    return responder.reply(body, status)",
    ),
    (
        "b11 a walrus inside an assignment",
        "alias = (body := {'detail': [1]})\n    return responder.reply(alias, status)",
    ),
    # Writing the key into a local
    (
        "w2 an annotated item store",
        "body = {}\n    body['detail']: list = [1]\n    return responder.reply(body, status)",
    ),
    (
        "w2 an augmented item store",
        "body = {}\n    body['detail'] += [1]\n    return responder.reply(body, status)",
    ),
    (
        "w4 update of pairs",
        "body = {}\n    body.update([('detail', [1])])\n    return responder.reply(body, status)",
    ),
    (
        "w4 update of a splat",
        "body = {}\n    body.update(**{'detail': [1]})\n    return responder.reply(body, status)",
    ),
    (
        "w6 or-equals",
        "body = {}\n    body |= {'detail': [1]}\n    return responder.reply(body, status)",
    ),
    (
        "w7 __setitem__",
        "body = {}\n    body.__setitem__('detail', [1])\n    return responder.reply(body, status)",
    ),
    (
        "w8 dict.update on it",
        "body = {}\n    dict.update(body, detail=[1])\n    return responder.reply(body, status)",
    ),
    (
        "w8 dict.__setitem__ on it",
        "body = {}\n    dict.__setitem__(body, 'detail', [1])\n    return responder.reply(body, status)",
    ),
    (
        "w8 dict.setdefault on it",
        "body = {}\n    dict.setdefault(body, 'detail', [1])\n    return responder.reply(body, status)",
    ),
    (
        "w9 operator.setitem",
        "body = {}\n    operator.setitem(body, 'detail', [1])\n    return responder.reply(body, status)",
    ),
    (
        "w9 operator.ior",
        "body = {}\n    operator.ior(body, {'detail': [1]})\n    return responder.reply(body, status)",
    ),
    (
        "w7 __ior__",
        "body = {}\n    body.__ior__({'detail': [1]})\n    return responder.reply(body, status)",
    ),
    (
        "w10 an item key through a constant",
        "body = {}\n    body[DETAIL] = [1]\n    return responder.reply(body, status)",
    ),
    (
        "w11 written in a nested function",
        "body = {}\n    def fill():\n        body['detail'] = [1]\n    fill()\n    return responder.reply(body, status)",
    ),
    (
        "w11 written in a lambda",
        "body = {}\n    fill = lambda: body.update(detail=[1])\n    fill()\n    return responder.reply(body, status)",
    ),
    (
        "w11 written in a comprehension",
        "body = {}\n    [body.update(detail=v) for v in [[1]]]\n    return responder.reply(body, status)",
    ),
    (
        "w12 written after the return",
        "if code:\n        return responder.reply(payload, status)\n    payload['detail'] = [1]\n    return payload",
    ),
    (
        "w13 written, then the name rebound",
        "payload = {}\n    payload['detail'] = [1]\n    payload = {}\n    return responder.reply(payload, status)",
    ),
    # Tying locals
    (
        "t2 an annotated alias",
        "body = {}\n    alias: dict = body\n    alias['detail'] = [1]\n    return responder.reply(body, status)",
    ),
    (
        "t3 a copy",
        "body = {'detail': [1]}\n    alias = body.copy()\n    return responder.reply(alias, status)",
    ),
    (
        "t4 dict of it",
        "body = {'detail': [1]}\n    alias = dict(body)\n    return responder.reply(alias, status)",
    ),
    (
        "t4 dict of its splat",
        "body = {'detail': [1]}\n    alias = dict(**body)\n    return responder.reply(alias, status)",
    ),
    (
        "t5 a literal splatting it",
        "body = {'detail': [1]}\n    alias = {**body, 'x': 1}\n    return responder.reply(alias, status)",
    ),
    (
        "t6 or, it on the left",
        "body = {'detail': [1]}\n    alias = body | OTHER\n    return responder.reply(alias, status)",
    ),
    (
        "t6 or, it on the right",
        "body = {'detail': [1]}\n    alias = OTHER | body\n    return responder.reply(alias, status)",
    ),
    (
        "t7 or-equals it",
        "body = {'detail': [1]}\n    alias = {}\n    alias |= body\n    return responder.reply(alias, status)",
    ),
    (
        "t8 update with it",
        "body = {'detail': [1]}\n    alias = {}\n    alias.update(body)\n    return responder.reply(alias, status)",
    ),
    (
        "t9 copy.copy",
        "body = {'detail': [1]}\n    alias = copy.copy(body)\n    return responder.reply(alias, status)",
    ),
    (
        "t9 copy.deepcopy",
        "body = {'detail': [1]}\n    alias = copy.deepcopy(body)\n    return responder.reply(alias, status)",
    ),
    (
        "t10 a conditional",
        "body = {'detail': [1]}\n    alias = body if code else {}\n    return responder.reply(alias, status)",
    ),
    (
        "t10 an or",
        "body = {'detail': [1]}\n    alias = body or {}\n    return responder.reply(alias, status)",
    ),
    (
        "t11 a walrus",
        "body = {'detail': [1]}\n    if (alias := body):\n        pass\n    return responder.reply(alias, status)",
    ),
    (
        "t12 chained",
        "alias = body = {}\n    body['detail'] = [1]\n    return responder.reply(alias, status)",
    ),
    (
        "t13 tuple unpacking",
        "body = {'detail': [1]}\n    alias, other = body, {}\n    return responder.reply(alias, status)",
    ),
    (
        "t14 cast",
        "body = {'detail': [1]}\n    alias = cast(dict, body)\n    return responder.reply(alias, status)",
    ),
    (
        "t15 ChainMap",
        "body = {'detail': [1]}\n    alias = ChainMap(body)\n    return responder.reply(alias, status)",
    ),
    (
        "t15 MappingProxyType",
        "body = {'detail': [1]}\n    alias = MappingProxyType(body)\n    return responder.reply(alias, status)",
    ),
    (
        "t16 a loop over it",
        "body = {}\n    for alias in (body,):\n        alias['detail'] = [1]\n    return responder.reply(body, status)",
    ),
    (
        "t17 copied in place",
        "body = {'detail': [1]}\n    return responder.reply(body.copy(), status)",
    ),
    (
        "t17 splatted in place",
        "body = {'detail': [1]}\n    return responder.reply({**body}, status)",
    ),
    (
        "t17 dict of it in place",
        "body = {'detail': [1]}\n    return responder.reply(dict(body), status)",
    ),
    ("t17 or-ed in place", "body = {'detail': [1]}\n    return responder.reply(body | {}, status)"),
    (
        "t19 an outer function's local",
        "body = {'detail': [1]}\n    def inner():\n        alias = body\n"
        "        return responder.reply(alias, status)\n    return inner",
    ),
    (
        "Codex's R2-M10: rebound after the alias",
        "body = {}\n    body['detail'] = [1]\n    alias = body\n    body = {}\n    return responder.reply(alias, status)",
    ),
]


#: Fable's G-2 forms and Codex's R2-M13 and R2-M14, which fix 6's list missed.
_FIX7_FORMS: list[tuple[str, str]] = [
    (
        "g2 a defaultdict given the key by a read",
        "body = defaultdict(list)\n    body['detail'].append(1)\n    return responder.reply(body, status)",
    ),
    (
        "g2 dict of zip",
        "body = dict(zip(['detail'], [[1]]))\n    return responder.reply(body, status)",
    ),
    (
        "g2 a comprehension over pairs",
        "body = {k: v for k, v in [('detail', [1])]}\n    return responder.reply(body, status)",
    ),
    (
        "g2 a module dict written here",
        "OTHER['detail'] = [1]\n    return responder.reply(OTHER, status)",
    ),
    (
        "g2 a comprehension copy",
        "body = {'detail': [1]}\n    alias = {k: v for k, v in body.items()}\n"
        "    return responder.reply(alias, status)",
    ),
    (
        "g2 a comprehension copy as the argument",
        "body = {'detail': [1]}\n    return responder.reply({k: v for k, v in body.items()}, status)",
    ),
    (
        "g2 dict of its items",
        "body = {'detail': [1]}\n    alias = dict(body.items())\n    return responder.reply(alias, status)",
    ),
    (
        "g2 its own type called on it",
        "body = {'detail': [1]}\n    alias = type(body)(body)\n    return responder.reply(alias, status)",
    ),
    (
        "g2 __copy__",
        "body = {'detail': [1]}\n    alias = body.__copy__()\n    return responder.reply(alias, status)",
    ),
    (
        "g2 a tuple's item",
        "body = {'detail': [1]}\n    alias = (body,)[0]\n    return responder.reply(alias, status)",
    ),
    (
        "g2 a star unpack",
        "body = {'detail': [1]}\n    alias, *rest = body, 1\n    return responder.reply(alias, status)",
    ),
    (
        "g2 with ... as",
        "body = {'detail': [1]}\n    with ctx(body) as alias:\n        return responder.reply(alias, status)",
    ),
    (
        "g2 a loop over a list",
        "body = {'detail': [1]}\n    parts = [body]\n    for alias in parts:\n"
        "        return responder.reply(alias, status)",
    ),
    (
        "g2 a JSON round trip",
        "body = {'detail': [1]}\n    alias = json.loads(json.dumps(body))\n"
        "    return responder.reply(alias, status)",
    ),
    (
        "R2-M13 a nested function's own import",
        "body = {}\n    def fill():\n        from operator import setitem as put\n"
        "        put(body, 'detail', [1])\n    fill()\n    return responder.reply(body, status)",
    ),
    (
        "R2-M14 fromkeys of a local key list",
        "keys = ['detail']\n    return responder.reply(dict.fromkeys(keys, [1]), status)",
    ),
]


def _as_error(source: str) -> str:
    """The same shape with `error` where `detail` was."""
    return (
        source.replace("'detail'", "'error'")
        .replace("detail=", "error=")
        .replace("DETAIL", "ERROR")
        .replace("ERRORS", "OTHER")
    )


def _fix6_module() -> ModuleType:
    module = ModuleType("planted")
    vars(module).update(
        ERRORS={"detail": [1]},
        OTHER={"error": 1},
        DETAILS_NS=types.SimpleNamespace(ERRORS={"detail": [1]}),
        OTHER_NS=types.SimpleNamespace(OTHER={"error": 1}),
        defaultdict=collections.defaultdict,
        json=json,
        DETAIL="detail",
        ERROR="error",
        copy=copy,
        operator=operator,
        cast=cast,
        OrderedDict=collections.OrderedDict,
        ChainMap=collections.ChainMap,
        MappingProxyType=types.MappingProxyType,
    )
    return module


def _fix6_violations(source: str) -> tuple[int, list[str]]:
    return detail_violations(
        f"def f(self, code, responder, status, payload, key, ctx, log):\n    {source}\n",
        "planted.py",
        _fix6_module(),
    )


#: Forms with more than the one site: a lambda's own call leaves the lambda (fix 8).
_FORM_SITES = {"w11 written in a lambda": 2}


@pytest.mark.parametrize(
    ("form", "source"),
    [pytest.param(form, src, id=form) for form, src in [*_DETAIL_FORMS, *_FIX7_FORMS]],
)
def test_a_detail_key_given_any_way_makes_a_site(form: str, source: str) -> None:
    checked, bad = _fix6_violations(source)
    assert checked == _FORM_SITES.get(form, 1)
    assert len(bad) == checked
    assert any("can't resolve responder.reply" in text for text in bad)


@pytest.mark.parametrize(
    "source",
    [pytest.param(_as_error(src), id=form) for form, src in [*_DETAIL_FORMS, *_FIX7_FORMS]],
)
def test_the_same_shapes_with_another_key_are_left_alone(source: str) -> None:
    assert "detail" not in source
    assert _fix6_violations(source) == (0, [])


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "body = self.build(code)\n    return responder.reply(body, status)",
            id="B2 a helper's return",
        ),
        pytest.param(
            "body = {}\n    alias = self.wrap(body)\n    alias['x'] = 1\n    return responder.reply(alias, status)",
            id="B2 a helper's return, tied",
        ),
        pytest.param(
            "body = {}\n    self.fill(body)\n    return responder.reply(body, status)",
            id="B2 a helper writes it",
        ),
        pytest.param(
            "body = {key: [1]}\n    return responder.reply(body, status)", id="an opaque key"
        ),
        pytest.param("return self.helper(payload, code)", id="no detail at all"),
        pytest.param(
            "body = {'detail': [1]}\n    self.reply(body, status)\n    return None",
            id="not returned",
        ),
    ],
)
def test_a_function_that_doesnt_mention_detail_is_left_alone(source: str) -> None:
    assert _fix6_violations(source) == (0, [])


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "body = {'error': {'detail': [1]}}\n    return responder.reply(body, status)",
            id="nested under another key",
        ),
        pytest.param(
            "body = {}\n    body.get('x', {'detail': [1]})\n    return responder.reply(body, status)",
            id="a method that doesn't write",
        ),
        pytest.param(
            "body = {}\n    body.pop('detail', None)\n    return responder.reply(body, status)",
            id="a method given the key that doesn't write it",
        ),
        pytest.param(
            "items = []\n    items += {'detail': [1]}\n    return responder.reply(items, status)",
            id="another augmented operator",
        ),
        pytest.param(
            "other = {'detail': [1]}\n    body = {}\n    return responder.reply(body, status)",
            id="an untied local has it",
        ),
        pytest.param(
            "body = {}\n    x = body.get('detail')\n    return responder.reply(body, status)",
            id="Fable's detail read only",
        ),
        pytest.param(
            "other = {'detail': [1]}\n    body = {'ok': 1}\n    log(other)\n"
            "    return responder.reply(body, status)",
            id="Fable's other local has it",
        ),
        pytest.param(
            "body = self.build(code, detail=True)\n    return responder.reply(body, status)",
            id="B2 narrowed: a helper's return where detail is mentioned",
        ),
    ],
)
def test_any_mention_of_detail_makes_a_site(source: str) -> None:
    """Guards fix 6 and earlier kept out: they mention `detail`, so they're sites now."""
    checked, bad = _fix6_violations(source)
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


@pytest.mark.parametrize(
    "key",
    [
        pytest.param("'det' + 'ail'", id="concatenated"),
        pytest.param("f'{DET}ail'", id="an f-string"),
        pytest.param("''.join(['det', 'ail'])", id="joined"),
        pytest.param("chr(100) + 'etail'", id="chr"),
    ],
)
def test_a_detail_key_spelled_only_by_computation_stays_out(key: str) -> None:
    """B4: nobody writes the key this way by accident."""
    module = _fix6_module()
    vars(module).update(DET="det")
    source = f"def f(self, responder, status):\n    body = {{{key}: [1]}}\n    return responder.reply(body, status)\n"
    assert detail_violations(source, "planted.py", module) == (0, [])


def test_a_detail_key_parsed_from_a_string_stays_out() -> None:
    """B4 too: the key is only inside a JSON string."""
    source = (
        "def f(self, responder, status):\n"
        "    body = json.loads('{\"detail\": [1]}')\n"
        "    return responder.reply(body, status)\n"
    )
    assert detail_violations(source, "planted.py", _fix6_module()) == (0, [])


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "response = responder.reply(payload, status)\n    return response",
            id="through a name",
        ),
        pytest.param("return None if code else responder.reply(payload, status)", id="an arm"),
        pytest.param("return code or responder.reply(payload, status)", id="an or"),
    ],
)
def test_a_call_returned_another_way_counts_as_returned(source: str) -> None:
    """Fix 7: a call whose result is returned through a name or a conditional arm."""
    checked, bad = _fix6_violations(f"x = 'detail'\n    {source}")
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


class _Templates:
    """An imported object holding the key in an attribute, with no source to read."""

    def __init__(self) -> None:
        self.body = {"detail": [1]}


def test_a_literal_detail_mapping_alone_is_a_site() -> None:
    """Every argument a literal, so only the literal itself can make it a site."""
    checked, bad = _fix6_violations("return responder.reply({'detail': [1]})")
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


def test_only_literal_arguments_stay_out_even_where_detail_is_mentioned() -> None:
    """A literal without a `detail` key can't carry one, whatever else the function says."""
    assert _fix6_violations("x = 'detail'\n    return responder.reply({'error': 1}, 400)") == (
        0,
        [],
    )


def test_a_module_list_holding_a_detail_mapping_mentions_it() -> None:
    module = ModuleType("planted")
    vars(module).update(TEMPLATES=[{"detail": [1]}])
    source = "def f(responder, status):\n    return responder.reply(TEMPLATES[0], status)\n"
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


def test_a_parameter_default_mentions_detail() -> None:
    """Fable's G-2 parameter default: the whole def counts, defaults too."""
    source = "def f(self, responder, status, body={'detail': [1]}):\n    return responder.reply(body, status)\n"
    checked, bad = detail_violations(source, "planted.py", _fix6_module())
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


def test_an_enclosing_functions_assignment_mentions_detail() -> None:
    """A name the function reads from an enclosing function counts by its assignment there."""
    source = (
        "def outer(responder, status):\n"
        "    body = {'detail': [1]}\n"
        "    def inner():\n"
        "        return responder.reply(body, status)\n"
        "    return inner\n"
    )
    checked, bad = detail_violations(source, "planted.py", _fix6_module())
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


def test_an_objects_attribute_mentions_detail() -> None:
    module = ModuleType("planted")
    vars(module).update(TEMPLATES=_Templates())
    source = "def f(responder, status):\n    return responder.reply(TEMPLATES.body, status)\n"
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


def test_a_module_assignment_mentions_detail() -> None:
    """A module-level name the function reads counts by its assignment in the module."""
    source = (
        "TEMPLATE = dict(detail=[1])\n"
        "def f(responder, status):\n"
        "    return responder.reply(TEMPLATE, status)\n"
    )
    checked, bad = detail_violations(source, "planted.py", None)
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


# Fix 8: what leaves the function, the mention scope, exception handlers.

#: Ruling 1: a call on a local value whose result leaves the function, with any
#: argument that isn't a literal, in a function that mentions `detail`.
_LEAVES_FORMS: list[tuple[str, str]] = [
    ("H-1 return await", "body = {'detail': [1]}\n    return await responder.reply(body, status)"),
    (
        "a keyword argument",
        "body = {'detail': [1]}\n    return responder.reply(payload=body, code=status)",
    ),
    ("a keyword splat", "body = {'detail': [1]}\n    return responder.reply(**{'payload': body})"),
    ("a star splat", "body = {'detail': [1]}\n    return responder.reply(*[body, status])"),
    ("in a returned tuple", "body = {'detail': [1]}\n    return responder.reply(body, status), 1"),
    ("yielded", "body = {'detail': [1]}\n    yield responder.reply(body, status)"),
    ("yielded from", "body = {'detail': [1]}\n    yield from responder.reply(body, status)"),
    (
        "a lambda's body",
        "body = {'detail': [1]}\n    send = lambda: responder.reply(body, status)\n    return send()",
    ),
    (
        "assigned, awaited, returned",
        "body = {'detail': [1]}\n    sent = await responder.reply(body, status)\n    return sent",
    ),
]


@pytest.mark.parametrize("source", [pytest.param(src, id=form) for form, src in _LEAVES_FORMS])
def test_a_call_whose_result_leaves_the_function_is_judged(source: str) -> None:
    kind = "async def" if "await" in source else "def"
    checked, bad = detail_violations(
        f"{kind} f(self, responder, status):\n    {source}\n", "planted.py", _fix6_module()
    )
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


def test_a_bare_names_result_in_a_returned_tuple_is_not_a_response() -> None:
    """Ruling A, modelled on vehicle_json.py: a converter bound off a parameter, its
    result returned in a tuple. The bare-name rule judges only the return value."""
    source = (
        "def f(run, data):\n"
        "    convert = run.convert\n"
        "    def inner(row):\n"
        "        value = convert(data)\n"
        "        return row, value\n"
        "    return inner\n"
    )
    assert detail_violations(source, "planted.py", None) == (0, [])


def test_a_bare_names_awaited_return_is_judged() -> None:
    """The bare-name rule still sees the return value through an `await`."""
    source = "async def f(make, status):\n    return await make(status)\n"
    checked, bad = detail_violations(source, "planted.py", None)
    assert checked == 1
    assert "can't resolve make" in bad[0]


#: Ruling 2: the mention scope follows definitions. Each module source defines
#: something with `detail` in it; the function only reads it.
_DEFINED_HEAD = (
    "import enum\n"
    "from pydantic import BaseModel\n"
    "KEY = 'detail'\n"
    "class Keys:\n"
    "    DETAIL = 'detail'\n"
    "class EKeys(enum.Enum):\n"
    "    DETAIL = 'detail'\n"
    "class ErrorBody(BaseModel):\n"
    "    detail: list[int] = []\n"
    "ERRS = {}\n"
    "ERRS['detail'] = [1]\n"
    "def build(code):\n"
    "    return {'detail': [code]}\n"
)


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("payload = {KEY: [1]}", id="a module constant's key"),
        pytest.param("payload = {Keys.DETAIL: [1]}", id="H-2 a class attribute's key"),
        pytest.param("payload = {EKeys.DETAIL.value: [1]}", id="H-2 an enum member's value"),
        pytest.param(
            "payload = ErrorBody(**data).model_dump()", id="H-3 a model with a detail field"
        ),
        pytest.param("payload = ERRS", id="a module dict filled at module level"),
    ],
)
def test_a_definition_the_function_reads_mentions_detail(body: str) -> None:
    module = ModuleType("planted")
    exec(_DEFINED_HEAD, vars(module))  # noqa: S102  # the module the source defines
    source = (
        _DEFINED_HEAD
        + f"def f(self, responder, status, data):\n    {body}\n    return responder.reply(payload, status)\n"
    )
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


def test_an_imported_modules_mapping_mentions_detail() -> None:
    """R2-M16: `cfg.PAYLOAD` read off an imported module, flagged at 4ae2c31a and
    lost when fix 7 deleted the tie logic."""
    cfg = ModuleType("cfg")
    vars(cfg).update(PAYLOAD={"detail": [1]})
    module = ModuleType("planted")
    vars(module).update(cfg=cfg)
    source = "def f(self, responder, status):\n    return responder.reply(cfg.PAYLOAD, status)\n"
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


def test_an_enclosing_functions_body_mentions_detail() -> None:
    """H-2: the outer function writes the key; the inner one returns the call."""
    source = (
        "def outer(responder, status):\n"
        "    body = {}\n"
        "    body['detail'] = [1]\n"
        "    def inner():\n"
        "        return responder.reply(body, status)\n"
        "    return inner\n"
    )
    checked, bad = detail_violations(source, "planted.py", None)
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            _DEFINED_HEAD + "def f(self, responder, status):\n    payload = build(status)\n"
            "    return responder.reply(payload, status)\n",
            id="B2 a helper's return",
        ),
        pytest.param(
            "def f(self, responder, status, payload):\n    return responder.reply(payload, status)\n",
            id="B2 a parameter mapping",
        ),
    ],
)
def test_a_mapping_that_crosses_a_function_boundary_stays_out(source: str) -> None:
    """B2: a mapping is judged in the function that builds it."""
    module = ModuleType("planted")
    exec(_DEFINED_HEAD, vars(module))  # noqa: S102  # the module the source defines
    assert detail_violations(source, "planted.py", module) == (0, [])


#: Ruling B: an exception handler registered for an int pins its response's status.
_HANDLER_BODY = (
    "    from fastapi.exception_handlers import http_exception_handler\n"
    "    {decorator}\n"
    "    async def handler(request, exc):\n"
    "        return await http_exception_handler(request, exc)\n"
)


@pytest.mark.parametrize(
    ("decorator", "judged"),
    [
        pytest.param("@app.exception_handler(404)", False, id="registered for 404"),
        pytest.param("@app.exception_handler(422)", True, id="registered for 422"),
        pytest.param("@app.exception_handler(HTTPException)", True, id="registered for a class"),
        pytest.param("@app.exception_handler(code)", True, id="registered for a name"),
    ],
)
def test_an_exception_handler_registered_for_a_status_returns_that_status(
    decorator: str, judged: bool
) -> None:
    """(`app.exception_handler(422)` is a site of its own: a local value's method given 422.)"""
    source = "def setup(app, code):\n" + _HANDLER_BODY.format(decorator=decorator)
    _, bad = detail_violations(source, "planted.py", None)
    reason = "http_exception_handler builds a response whose status or detail can't be proven"
    assert any(reason in text for text in bad) is judged


def test_add_exception_handler_for_a_status_returns_that_status() -> None:
    source = (
        "from fastapi.exception_handlers import http_exception_handler\n"
        "async def handler(request, exc):\n"
        "    return await http_exception_handler(request, exc)\n"
        "def setup(app):\n"
        "    app.add_exception_handler(404, handler)\n"
    )
    assert detail_violations(source, "planted.py", None) == (0, [])


@pytest.mark.parametrize(
    ("decorator", "statement", "judged"),
    [
        pytest.param(
            "@app.exception_handler(404)",
            "raise responder.fail(detail=payload)",
            True,
            id="raised in a 404 handler",
        ),
        pytest.param(
            "@app.exception_handler(404)",
            "return responder.fail(detail=payload)",
            True,
            id="returned without the exception",
        ),
        pytest.param(
            "@app.exception_handler(404)",
            "return responder.fail(exc, detail=payload)",
            False,
            id="returned, handed the exception",
        ),
        pytest.param(
            "@app.exception_handler(404)",
            "raise responder.fail(exc, detail=payload)",
            True,
            id="raised, handed the exception",
        ),
        pytest.param(
            "@app.exception_handler(404)",
            "return responder.fail(exc, 422, detail=payload)",
            True,
            id="handed the exception and a 422",
        ),
        pytest.param(
            "@app.exception_handler(True)",
            "return responder.fail(exc, detail=payload)",
            True,
            id="handed the exception, registered for a bool",
        ),
    ],
)
def test_what_a_status_pin_leaves_judged(decorator: str, statement: str, judged: bool) -> None:
    """The pin is the exception's status: a raise escapes the handler, a call not handed
    the exception picks its own status, and a bool isn't an int literal."""
    source = (
        "def setup(app, responder, payload):\n"
        f"    {decorator}\n"
        "    async def handler(request, exc):\n"
        f"        {statement}\n"
    )
    _, bad = detail_violations(source, "planted.py", None)
    assert any("can't resolve responder.fail" in text for text in bad) is judged


@pytest.mark.parametrize(
    ("status", "site"),
    [
        pytest.param("status_code=422", True, id="an explicit 422"),
        pytest.param("status_code=code", True, id="a status in a name"),
        pytest.param("status_code=exc.status_code", False, id="the exception's status"),
        pytest.param("exc.status_code", False, id="the exception's status, positional"),
        pytest.param("status_code=request.status_code", True, id="another parameter's status"),
    ],
)
def test_a_404_handlers_response_keeps_a_status_it_spells_out(status: str, site: bool) -> None:
    """Starlette picks the handler by the exception's status; the response can carry any."""
    source = (
        "from fastapi.responses import JSONResponse\n"
        "def setup(app, code):\n"
        "    @app.exception_handler(404)\n"
        "    async def handler(request, exc):\n"
        f"        return JSONResponse({{'detail': [1]}}, {status})\n"
    )
    checked, bad = detail_violations(source, "planted.py", None)
    assert (checked, bool(bad)) == ((1, True) if site else (0, False))


def test_a_handler_without_an_exception_parameter_is_judged() -> None:
    """No parameter to take a status from, so nothing it returns is pinned."""
    source = (
        "def setup(app, responder, payload):\n"
        "    @app.exception_handler(404)\n"
        "    async def handler(request):\n"
        "        return responder.fail(request, detail=payload)\n"
    )
    _, bad = detail_violations(source, "planted.py", None)
    assert any("can't resolve responder.fail" in text for text in bad)


def test_a_returned_call_given_content_is_a_site() -> None:
    """The literal holds no `detail` and nothing mentions it: the `content` keyword alone counts."""
    source = "def f(responder):\n    return responder.reply(content={'errors': [1]})\n"
    checked, bad = detail_violations(source, "planted.py", None)
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


@pytest.mark.parametrize(
    ("planted", "argument"),
    [
        pytest.param(
            {"SETTINGS": types.SimpleNamespace(inner=types.SimpleNamespace(key="detail"))},
            "SETTINGS",
            id="an attribute of an object's attribute",
        ),
        pytest.param({"KEYS": {"error": "detail"}}, "{KEYS['error']: [1]}", id="a mapping's value"),
    ],
)
def test_a_value_read_without_a_statement_is_searched(
    planted: dict[str, object], argument: str
) -> None:
    """A name with no statement in the module (planted, or set from elsewhere) is read by value."""
    module = ModuleType("planted")
    vars(module).update(planted)
    source = f"def f(self, responder, status):\n    return responder.reply({argument}, status)\n"
    checked, bad = detail_violations(source, "planted.py", module)
    assert checked == 1
    assert "can't resolve responder.reply" in bad[0]


# Fix 9. A handler with every registration an int other than 422 that only reads
# its exception keeps the status it takes from it (rulings 1 and 2, J-1).

_HANDLER_HEAD = (
    "from fastapi.exception_handlers import http_exception_handler\n"
    "from fastapi.responses import JSONResponse\n"
    "from starlette.exceptions import HTTPException\n"
)


def _handler_violations(registrations: str, body: str, after: str = "") -> tuple[int, list[str]]:
    module = ModuleType("planted")
    exec(_HANDLER_HEAD, vars(module))  # noqa: S102  # the probe's own imports
    source = (
        _HANDLER_HEAD
        + "def setup(app, audit):\n"
        + "".join(f"    {line}\n" for line in registrations.splitlines())
        + "    async def h(request, exc):\n"
        + "".join(f"        {line}\n" for line in body.splitlines())
        + "".join(f"    {line}\n" for line in after.splitlines())
    )
    return detail_violations(source, "planted.py", module)


_RETURNS_ITS_STATUS = "return JSONResponse({'detail': [1]}, status_code=exc.status_code)"
_HANDS_IT_ON = "return await http_exception_handler(request, exc)"


def _its_response_is_judged(bad: list[str]) -> bool:
    """Whether the handler's own response is flagged, not a registration call (an
    `exception_handler(422)` is a site of its own)."""
    return any(
        "content={'detail': [1]}" in text or "http_exception_handler builds" in text for text in bad
    )


@pytest.mark.parametrize(
    ("body", "site"),
    [
        pytest.param(_RETURNS_ITS_STATUS, False, id="only read"),
        pytest.param(_HANDS_IT_ON, False, id="handed to the covered call"),
        pytest.param("exc.status_code = 422\n" + _RETURNS_ITS_STATUS, True, id="status written"),
        pytest.param(
            "exc.status_code = 422\nexc.detail = [1]\n" + _HANDS_IT_ON,
            True,
            id="J-1 written then handed on",
        ),
        pytest.param("exc.status_code += 318\n" + _RETURNS_ITS_STATUS, True, id="augmented"),
        pytest.param("del exc.headers\n" + _RETURNS_ITS_STATUS, True, id="deleted through it"),
        pytest.param(
            "setattr(exc, 'status_code', 422)\n" + _RETURNS_ITS_STATUS, True, id="setattr"
        ),
        pytest.param("vars(exc)['status_code'] = 422\n" + _RETURNS_ITS_STATUS, True, id="vars"),
        pytest.param("audit(exc)\n" + _RETURNS_ITS_STATUS, True, id="handed to a helper"),
        pytest.param("audit(exc.detail)\n" + _RETURNS_ITS_STATUS, True, id="its detail handed on"),
        pytest.param(
            "audit(record=exc.detail)\n" + _RETURNS_ITS_STATUS,
            True,
            id="its detail handed on by keyword",
        ),
        pytest.param("exc.with_traceback(None)\n" + _RETURNS_ITS_STATUS, True, id="a method on it"),
        pytest.param("other = exc\n" + _RETURNS_ITS_STATUS, True, id="aliased"),
        pytest.param("exc = HTTPException(422, [1])\n" + _HANDS_IT_ON, True, id="rebound"),
    ],
)
def test_the_pin_holds_only_while_the_exception_is_only_read(body: str, site: bool) -> None:
    """Ruling 1 (R2-M20): writing the exception, or handing it anywhere but the call
    the pin covers, voids the pin."""
    _, bad = _handler_violations("@app.exception_handler(404)", body)
    assert _its_response_is_judged(bad) is site


@pytest.mark.parametrize(
    ("registrations", "after", "site"),
    [
        pytest.param("@app.exception_handler(404)", "", False, id="404 alone"),
        pytest.param(
            "@app.exception_handler(404)\n@app.exception_handler(410)", "", False, id="404 and 410"
        ),
        pytest.param(
            "@app.exception_handler(404)\n@app.exception_handler(422)", "", True, id="404 and 422"
        ),
        pytest.param(
            "@app.exception_handler(404)",
            "app.add_exception_handler(422, h)",
            True,
            id="J-1 404 and a later 422",
        ),
        pytest.param(
            "@app.exception_handler(404)",
            "app.add_exception_handler(HTTPException, h)",
            True,
            id="404 and a class",
        ),
        pytest.param(
            "@app.exception_handler(404)",
            "app.add_exception_handler(handler=h, exc_class_or_status_code=422)",
            True,
            id="by keyword",
        ),
        pytest.param(
            "@app.exception_handler(exc_class_or_status_code=422)",
            "",
            True,
            id="a 422 decorator by keyword",
        ),
        pytest.param(
            "@app.exception_handler(exc_class_or_status_code=404)",
            "",
            False,
            id="a 404 decorator by keyword",
        ),
    ],
)
def test_every_registration_counts(registrations: str, after: str, site: bool) -> None:
    """Ruling 2 (R2-M21): pinned only when every registration is an int other than 422."""
    _, bad = _handler_violations(registrations, _RETURNS_ITS_STATUS, after)
    assert _its_response_is_judged(bad) is site


# Ruling 3 (R2-M22) and its widening (J-2): what leaves the function, to a fixpoint.


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "response = responder.reply(body, status)\n    result = response\n    return result",
            id="R2-M22 an alias",
        ),
        pytest.param(
            "a = responder.reply(body, status)\n    b = a\n    c = b\n    return c",
            id="a three-name chain",
        ),
        pytest.param(
            "if (r := responder.reply(body, status)):\n        pass\n    return r",
            id="a walrus alias",
        ),
        pytest.param(
            "resp, n = responder.reply(body, status), 1\n    return resp", id="an unpacked alias"
        ),
        pytest.param(
            "resp, note = responder.reply(body, status), responder.log(body)\n    return resp",
            id="an unpacked alias, the other item kept",
        ),
        pytest.param(
            "first, *rest = [responder.reply(body, status)]\n    return first",
            id="a starred unpacking",
        ),
        pytest.param(
            "for r in [responder.reply(body, status)]:\n        return r\n    return None",
            id="a for target",
        ),
        pytest.param(
            "out = []\n    out.append(responder.reply(body, status))\n    return out",
            id="a method on a returned name",
        ),
        pytest.param(
            "out = {}\n    out['r'] = responder.reply(body, status)\n    return out",
            id="an item stored in a returned name",
        ),
        pytest.param(
            "out = {}\n    out['r'] = responder.reply(body, status)\n    return out['r']",
            id="an item read back off a local",
        ),
        pytest.param(
            "return {'r': responder.reply(body, status)}", id="a value in a returned dict"
        ),
        pytest.param(
            "out = Box()\n    out.r = responder.reply(body, status)\n    return out",
            id="an attribute stored in a returned name",
        ),
        pytest.param(
            "self.response = responder.reply(body, status)\n    return None", id="stored on self"
        ),
        pytest.param(
            "REGISTRY['r'] = responder.reply(body, status)\n    return None",
            id="stored in a global",
        ),
        pytest.param(
            "global LAST\n    LAST = responder.reply(body, status)\n    return None",
            id="a global rebound",
        ),
        pytest.param(
            "rs = [responder.reply(body, status)]\n    return [r for r in rs]",
            id="a comprehension over a returned list",
        ),
    ],
)
def test_what_leaves_the_function_is_followed_to_a_fixpoint(source: str) -> None:
    for payload, site in (("{'detail': [1]}", True), ("{'error': 1}", False)):
        full = f"def f(self, responder, status, Box):\n    body = {payload}\n    {source}\n"
        checked, bad = detail_violations(full, "planted.py", None)
        assert (checked, bool(bad)) == ((1, True) if site else (0, False)), (payload, source)


# Ruling 6 (J-2): the bare-name and builder rules follow what leaves when the call's
# own arguments mention `detail`.


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("return make(ARG, status) if data else None", id="a conditional arm"),
        pytest.param("r = make(ARG, status)\n    return r", id="through a name"),
        pytest.param("yield make(ARG, status)", id="yielded"),
        pytest.param("return make(ARG, status), 1", id="a tuple item"),
    ],
)
def test_a_bare_name_handed_a_detail_mapping_is_judged_wherever_it_leaves(source: str) -> None:
    for argument, site in (
        ("{'detail': [1]}", True),
        ("body", True),
        ("PAYLOAD", True),
        ("{'error': 1}", False),
    ):
        module = ModuleType("planted")
        vars(module).update(PAYLOAD={"detail": [1]})
        full = (
            f"def f(self, status, data):\n    body = {{'detail': [1]}}\n"
            f"    {source.replace('ARG', argument)}\n"
        )
        checked, bad = detail_violations(full, "planted.py", module)
        assert (checked > 0 and bool(bad)) is site, (argument, source)


# Ruling 5 (R2-M24): every loop or recursion the pin reaches, and why it ends. None
# stops at a depth or an item count.

_WALKS: dict[str, tuple[str, ...]] = {
    "values, visited by id": ("_value_mentions_detail",),
    "schema references, visited": ("vet",),
    "a library's source, read once while it's being read (_LIBRARY_READING)": (
        "_library_sends_no_bad_422",
        "detail_violations",
        "_call_kind",
        "_call_kind_of",
    ),
    "module definitions, visited by (module, name)": (
        "_defined_with_detail",
        "_app_definition_mentions",
    ),
    "a name chain, the names followed kept": (
        "_Scope.resolve",
        "_is_text",
        "_arguments_mention_detail",
    ),
    "the enclosing frames, each once": ("_Scope.local", "_Scope.assigned"),
    "a nested conditional alias, as deep as the source": ("_options",),
    "source, every node once (values that leave: each id once)": (
        "_bindings",
        "_own_nodes",
        "_value_parts",
        "_root_name",
        "_chain",
        "_module_assigns",
        "_exception_only_read",
        "_leaving",
    ),
}


def _reached_walks(path: Path, entries: set[str]) -> set[str]:
    """Every function the pin reaches from its entry points that loops with `while` or
    calls back into itself, directly or through others. A call through an attribute is
    matched by name to every method of that name (over, never under)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            defs[node.name] = node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    defs[f"{node.name}.{item.name}"] = item
    methods: dict[str, set[str]] = {}
    for name in defs:
        if "." in name:
            methods.setdefault(name.split(".", 1)[1], set()).add(name)
    edges: dict[str, set[str]] = {}
    for name, func in defs.items():
        out: set[str] = set()
        for each in ast.walk(func):
            if isinstance(each, ast.Name) and isinstance(each.ctx, ast.Load):
                out.update(n for n in defs if n == each.id or n.startswith(f"{each.id}."))
            elif isinstance(each, ast.Attribute) and isinstance(each.ctx, ast.Load):
                base = each.value
                if not (isinstance(base, ast.Call) and ast.unparse(base.func) == "super"):
                    out.update(methods.get(each.attr, ()))
        edges[name] = out
    reached: set[str] = set()
    todo = list(entries)
    while todo:
        name = todo.pop()
        if name in reached or name not in defs:
            continue
        reached.add(name)
        todo.extend(edges[name])

    def back_to(start: str) -> bool:
        seen: set[str] = set()
        todo = list(edges[start] & reached)
        while todo:
            name = todo.pop()
            if name == start:
                return True
            if name not in seen:
                seen.add(name)
                todo.extend(edges[name] & reached)
        return False

    return {
        name
        for name in reached
        if back_to(name) or any(isinstance(n, ast.While) for n in ast.walk(defs[name]))
    }


def _stops_at_a_count(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """A `depth` parameter or comparison, or a slice that caps items (`[:500]`)."""
    names = [a.arg for a in [*func.args.args, *func.args.kwonlyargs]]
    for each in ast.walk(func):
        if isinstance(each, ast.Compare) and "depth" in ast.unparse(each):
            return True
        if isinstance(each, ast.Slice) and isinstance(each.upper, ast.Constant):
            bound = each.upper.value
            if isinstance(bound, int) and bound >= 200:
                return True
    return "depth" in names


def test_every_walk_the_pin_reaches_is_listed_and_none_stops_at_a_count() -> None:
    listed = {name for names in _WALKS.values() for name in names}
    path = Path(__file__)
    found = _reached_walks(path, {"detail_violations", "vet"})
    assert found - listed == set(), "a walk nobody classified"
    assert listed - found == set(), "a listed walk the pin no longer reaches"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            defs[node.name] = node
        elif isinstance(node, ast.ClassDef):
            defs.update(
                {f"{node.name}.{m.name}": m for m in node.body if isinstance(m, ast.FunctionDef)}
            )
    assert [name for name in sorted(listed) if _stops_at_a_count(defs[name])] == []


class _Slotted:
    __slots__ = ("payload",)

    def __init__(self, payload: object) -> None:
        self.payload = payload


def _nested_detail(levels: int) -> object:
    value: object = ["detail"]
    for _ in range(levels):
        value = [value]
    return value


_LOOPED: list[object] = ["error"]
_LOOPED.append(_LOOPED)


@pytest.mark.parametrize(
    ("value", "mentions"),
    [
        pytest.param(_nested_detail(40), True, id="40 deep"),
        pytest.param(_LOOPED, False, id="a list that holds itself"),
        pytest.param(collections.deque(["detail"]), True, id="a deque"),
        pytest.param(types.MappingProxyType({"detail": 1}), True, id="a mapping proxy"),
        pytest.param(types.SimpleNamespace(key="detail"), True, id="a namespace"),
        pytest.param(_Slotted("detail"), True, id="a slot"),
        pytest.param(iter(["error"]), True, id="an iterator counts"),
        pytest.param({"error": [1]}, False, id="nothing about detail"),
    ],
)
def test_a_values_mention_is_found_at_any_depth(value: object, mentions: bool) -> None:
    assert _value_mentions_detail(value) is mentions


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "def f(responder, status):\n    a = b\n    b = a\n    return a(status)\n",
            (1, ["planted.py:4 can't resolve a, so it might send a 422"]),
            id="a callee",
        ),
        pytest.param(
            "from fastapi import HTTPException\n"
            "def f(status):\n    a = b\n    b = a\n"
            "    raise HTTPException(status_code=422, detail=a)\n",
            (1, ["planted.py:5 detail=a"]),
            id="a detail",
        ),
    ],
)
def test_a_name_chain_that_leads_back_to_itself_ends(
    source: str, expected: tuple[int, list[str]]
) -> None:
    """It names nothing the pin can find, so it fails (unresolved, or not text)."""
    assert detail_violations(source, "planted.py", None) == expected
