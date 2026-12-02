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
import importlib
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


def _is_text(node: ast.expr, module: ModuleType | None) -> bool:
    """Whether `node` can only ever be a str."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _is_text(node.left, module) and _is_text(node.right, module)
    if isinstance(node, ast.Call) and not node.keywords:
        func = node.func
        if isinstance(func, ast.Name) and func.id == "str":
            return True
        if isinstance(func, ast.Attribute) and func.attr == "join":
            return _is_text(func.value, module)
        if isinstance(func, ast.Name) and module is not None:
            return _returns_str(getattr(module, func.id, None))
        return False
    if isinstance(node, ast.Name) and module is not None:
        return isinstance(getattr(module, node.id, None), str)
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and module:
        table = getattr(module, node.value.id, None)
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
    """Every call, with the name of the function it sits in."""

    def __init__(self) -> None:
        self.owner = ""
        self.found: list[tuple[str, ast.Call]] = []

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        outer, self.owner = self.owner, node.name
        self.generic_visit(node)
        self.owner = outer

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    def visit_Call(self, node: ast.Call) -> None:
        self.found.append((self.owner, node))
        self.generic_visit(node)


def _is_detail_body(content: ast.expr | None, module: ModuleType | None) -> bool:
    """`{"detail": <text>}` and nothing else, no splat."""
    return (
        isinstance(content, ast.Dict)
        and len(content.keys) == 1
        and isinstance(content.keys[0], ast.Constant)
        and content.keys[0].value == "detail"
        and _is_text(content.values[0], module)
    )


def _is_dumped_detail_body(content: ast.expr | None, module: ModuleType | None) -> bool:
    """`json.dumps({"detail": <text>})`, for a plain response."""
    return (
        isinstance(content, ast.Call)
        and ast.unparse(content.func) in ("json.dumps", "dumps")
        and len(content.args) == 1
        and not content.keywords
        and _is_detail_body(content.args[0], module)
    )


def _resolve_callable(func: ast.expr, module: ModuleType | None) -> object | None:
    """What a call's target is on its module, through attribute chains, or None."""
    if module is None:
        return None
    if isinstance(func, ast.Name):
        return getattr(module, func.id, None)
    if isinstance(func, ast.Attribute):
        owner = _resolve_callable(func.value, module)
        return getattr(owner, func.attr, None) if owner is not None else None
    return None


def _call_kind(func: ast.expr, module: ModuleType | None) -> str | None:
    """Whether a call builds an HTTP exception, a JSON response or a plain one.

    A class found on the module is judged by what it subclasses, so an alias
    can't hide it and a pydantic `*Response` isn't mistaken for one. A name
    that doesn't resolve falls back to its suffix; a bare `...Response` alias
    can't be told from a model that way, so only `Response` itself counts.
    """
    target = _resolve_callable(func, module)
    if isinstance(target, type):
        if issubclass(target, StarletteHTTPException):
            return "exception"
        if issubclass(target, StarletteJSONResponse):
            return "json"
        if issubclass(target, StarletteResponse):
            return "plain"
        return None
    if target is not None:
        return None
    name = ast.unparse(func).rsplit(".", 1)[-1]
    if name.endswith("HTTPException"):
        return "exception"
    if name.endswith(tuple(JSON_RESPONSES)):
        return "json"
    if name == "Response" or name.endswith(tuple(PLAIN_RESPONSES - {"Response"})):
        return "plain"
    return None


def detail_violations(source: str, path: str, module: ModuleType | None) -> tuple[int, list[str]]:
    """The 422 sites in `source` and the ones whose detail might not be a str.

    A site is any HTTPException or response whose status is 422 or can't be
    pinned to another code, plus every call to a status pass-through helper.
    """
    calls = _Calls()
    calls.visit(ast.parse(source))
    passthrough_bodies = {(home, name) for name, (home, *_) in STATUS_PASSTHROUGH.items()}
    checked, bad = 0, []
    for owner, node in calls.found:
        if (path, owner) in ENVELOPE_SITES | passthrough_bodies:
            continue
        func = ast.unparse(node.func)
        name = func.rsplit(".", 1)[-1]
        kind = _call_kind(node.func, module)
        where = f"{path}:{node.lineno}"
        if name in STATUS_PASSTHROUGH:
            _, keyword, position, default = STATUS_PASSTHROUGH[name]
            checked += 1
            if _has_splat(node) or _maybe_422(_arg(node, keyword, position), default):
                bad.append(f"{where} {func} may pass a 422 on")
        elif kind == "exception":
            if _has_splat(node):
                checked += 1
                bad.append(f"{where} {ast.unparse(node)}: a splat hides the detail")
                continue
            if not _maybe_422(_arg(node, "status_code", 0), 0):
                continue
            checked += 1
            detail = _arg(node, "detail", 1)
            if detail is not None and not _is_text(detail, module):
                bad.append(f"{where} detail={ast.unparse(detail)}")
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
            if not fits(content, module):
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
