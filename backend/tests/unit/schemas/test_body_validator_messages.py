"""A body validator's message is plain words, since the form's banner shows it as is.

A validator on a request body answers 422 at its own loc: ["body"] for a model
rule, the model's loc for one on a model the body holds (a line item, a policy
vehicle's coverage), the field's loc for a field rule. The frontend puts any of
these messages straight into the form's banner or a toast when no field takes
it. So it can't name a field the way code does (`due_mileage_km`, `end_date`):
the user never sees those names. This reads every model validator, field
validator (`@field_validator`, shared ones like `reject_null` too) and Annotated
After, Before, Plain or Wrap validator on every JSON request body the API
publishes and on every model nested in one, wherever the model lives, and checks
the message of every exception each one raises or builds (an error factory
too), following the app code it calls, plus every assert's message. A field
type that builds its own schema is refused, apart from `_PLAIN_LIBRARY_TYPES`.
For an app exception with its own `__init__`, it also reads the message that
`__init__` writes (see `_init_texts`). A library or builtin call (`int(v)`,
`date.fromisoformat(v)`) would put the library's own words in the 422, so one is
refused unless it's in `_QUIET_CALLS` (in the shape `_QUIET_WHEN` allows), is a
named callable given only literals, or sits in a `try` that catches ValueError.
So is building an app Enum or model ("'x' is not a valid Kind"); building any
other app class reads its `__init__` (a dataclass's `__post_init__`). The probes at the bottom list each shape it reads
through and each one it refuses, which fails the test. `_called` lists the call
shapes it doesn't follow.
"""

import ast
import builtins
import dataclasses
import enum
import importlib
import inspect
import json
import re
import sys
import textwrap
import typing
import unicodedata
import uuid
import warnings
from collections.abc import Callable, Iterator
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path, PurePath
from types import ModuleType
from typing import Annotated, Any, ClassVar, Self, TypeAliasType, TypedDict, cast, is_typeddict
from zoneinfo import ZoneInfo

import pytest
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    EmailStr,
    PlainValidator,
    WrapValidator,
    field_validator,
    model_validator,
    validator,
)
from pydantic_core import CoreSchema, core_schema

from app.constants.fuel import UNKNOWN_FUEL_TYPE
from app.main import app
from app.schemas._nullability import NULL_REFUSED, reject_null
from app.schemas.fuel import FILL_UP_NEEDS_AMOUNT, FILL_UP_NEEDS_READING
from app.schemas.service_visit import LINE_ITEMS_MIXED_UP, LINK_NEEDS_FLAG

#: A code name: lower case words joined by underscores, like `due_date`.
SNAKE_NAME = re.compile(r"\b[a-z]+(?:_[a-z0-9]+)+\b")


def _followed(module_name: str) -> bool:
    """Code the sweep reads through: the app's, and this file's own probes below."""
    return module_name == "app" or module_name.startswith(("app.", __name__))


def _published_body_names() -> set[str]:
    """The component names every published JSON request body refers to."""
    named: set[str] = set()
    spec = app.openapi()
    for item in spec["paths"].values():
        for operation in item.values():
            content = operation.get("requestBody", {}).get("content", {})
            schema = content.get("application/json", {}).get("schema", {})
            for ref in re.findall(r"#/components/schemas/([A-Za-z0-9_]+)", repr(schema)):
                named.add(ref.removesuffix("-Input"))
    return named


def _body_models() -> dict[str, type[BaseModel]]:
    """Every BaseModel a published JSON body refers to, found in any loaded app module.

    The routes have all been imported by `app.main`, so every body model is in
    some loaded `app.*` module. A name that resolves to no model, or to two
    different ones, fails here.
    """
    named = _published_body_names()
    models: dict[str, type[BaseModel]] = {}
    for module_name, module in list(sys.modules.items()):
        if not module_name.startswith("app."):
            continue
        for name, obj in vars(module).items():
            if name in named and isinstance(obj, type) and issubclass(obj, BaseModel):
                kept = models.setdefault(name, obj)
                assert kept is obj, f"two body models named {name}: {kept} and {obj}"
    missing = named - set(models)
    assert not missing, f"published body models the sweep can't find: {sorted(missing)}"
    return models


def _own_code(target: object) -> Callable[..., Any] | None:
    """A function the sweep reads through, or None for code it doesn't own.
    A cached one (`functools.cache`) is read through to the function it wraps."""
    func = getattr(target, "__func__", target)
    if callable(func) and hasattr(func, "__wrapped__"):
        func = inspect.unwrap(func)
    if inspect.isfunction(func) and _followed(func.__module__):
        return func
    return None


def _owned(obj: object) -> bool:
    """Whether a module or class is code the sweep reads through."""
    name = obj.__name__ if isinstance(obj, ModuleType) else getattr(obj, "__module__", "")
    return isinstance(name, str) and _followed(name)


def _imported_from(node: ast.ImportFrom, name: str) -> object | None:
    """What `from module import name` binds, or None if it can't be found."""
    if node.level or node.module is None:
        return None  # a relative import
    try:
        module = importlib.import_module(node.module)
        if hasattr(module, name):
            return getattr(module, name)
        return importlib.import_module(f"{node.module}.{name}")
    except ImportError:
        return None


def _local_imports(tree: ast.AST) -> tuple[dict[str, object], list[str]]:
    """The names a function imports for itself, and a reason for each it can't resolve."""
    bound: dict[str, object] = {}
    reasons: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                try:
                    module = importlib.import_module(alias.name)
                except ImportError:
                    reasons.append(f"<unreadable import {alias.name}>")
                    continue
                if alias.asname:
                    bound[alias.asname] = module
                else:
                    top = alias.name.partition(".")[0]
                    bound[top] = sys.modules[top]
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                found = _imported_from(node, alias.name)
                if found is None:
                    reasons.append(f"<unreadable import {ast.unparse(node)}>")
                else:
                    bound[alias.asname or alias.name] = found
    return bound, reasons


def _local_names(func_def: ast.AST) -> set[str]:
    """Names a function binds itself (arguments, assignments, nested defs), imports aside."""
    names: set[str] = set()
    for node in ast.walk(func_def):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if node is not func_def:
                names.add(node.name)
    return names


def _called(
    node: ast.Call, scope: dict[str, object], local: set[str], owner: type
) -> Callable[..., Any] | str | None:
    """What a call reaches: a function to read through, a reason it can't be read, or None.

    Reads through a bare-name function, `self.x()` / `cls.x()`, and a chain from a
    module or class (`module.func()`, `module.Class.method()`). Refuses a call
    to a local or closure name, `self.x()` that isn't there, a method on a
    field's value (`self.x.y()`, even `self.vin.strip()`), `super().x()`, a
    local that hides an owned module or class, and a chain that stops
    resolving inside owned code or ends on something that isn't a function
    (`module.Class()`). Not followed here: a bare-name class (`Thing()`; an
    exception class's own `__init__` is read by `_init_texts`, any other app
    class's by `_constructor_texts`), a method
    on any other local value (`data.get()`), a call on a subscript or another
    call's result (`TABLE[key].method()`, `RULES[kind](self)`), a chain through a
    module-level instance (`module.INSTANCE.method()`), and anything rooted
    outside the app. `_foreign_call` then names each of those for `_QUIET_CALLS`,
    so none passes without a word.
    """
    target = node.func
    if isinstance(target, ast.Name):
        if target.id in local:
            return f"<unreadable call to the local name {target.id}>"
        if target.id not in scope and not hasattr(builtins, target.id):
            return f"<unreadable call to {target.id}, which isn't a module name>"
        return _own_code(scope.get(target.id))
    if not isinstance(target, ast.Attribute):
        return None
    attrs: list[str] = []
    root: ast.expr = target
    while isinstance(root, ast.Attribute):
        attrs.insert(0, root.attr)
        root = root.value
    if isinstance(root, ast.Call) and isinstance(root.func, ast.Name) and root.func.id == "super":
        return f"<unreadable call {ast.unparse(target)}>"
    if not isinstance(root, ast.Name):
        return None
    if root.id in ("self", "cls"):
        if len(attrs) > 1:
            return f"<unreadable call {ast.unparse(target)}, a method on a field's value>"
        method = inspect.getattr_static(owner, attrs[0], None)
        if method is None:
            return f"<unreadable call {ast.unparse(target)}, which isn't on {owner.__name__}>"
        return _own_code(method)
    if root.id in local:
        # A local value's method is skipped, unless the local hides owned code.
        hidden = scope.get(root.id)
        if isinstance(hidden, ModuleType | type) and _owned(hidden):
            return f"<unreadable call {ast.unparse(target)}, a local hides {root.id}>"
        return None
    found = scope.get(root.id)
    for attr in attrs:
        if not isinstance(found, ModuleType | type) or not _owned(found):
            return None
        found = (
            getattr(found, attr, None)
            if isinstance(found, ModuleType)
            else inspect.getattr_static(found, attr, None)
        )
        if found is None:
            return f"<unreadable call {ast.unparse(target)}>"
    return _own_code(found) or f"<unreadable call {ast.unparse(target)}>"


def _qualified(obj: object) -> str:
    """A callable's dotted name, the key `_QUIET_CALLS` is looked up by."""
    target = getattr(obj, "__func__", obj)
    owner = getattr(target, "__self__", None)
    module = getattr(target, "__module__", None) or getattr(owner, "__module__", None)
    name = getattr(target, "__qualname__", None) or type(target).__qualname__
    return f"{module or 'builtins'}.{name}"


def _foreign_call(node: ast.Call, scope: dict[str, object], local: set[str]) -> str | None:
    """A name for a call `_called` skips: a library's or a builtin's, a method on a
    value the sweep can't type (".strip"), or a call on a computed callable. None
    for app code and exception classes, which are read elsewhere."""
    target = node.func
    if isinstance(target, ast.Name):
        if target.id in local:
            return None  # _called refuses it
        found = scope[target.id] if target.id in scope else getattr(builtins, target.id, None)
    elif isinstance(target, ast.Attribute):
        attrs: list[str] = []
        root: ast.expr = target
        while isinstance(root, ast.Attribute):
            attrs.insert(0, root.attr)
            root = root.value
        if not isinstance(root, ast.Name):
            return f".{target.attr}"  # on a literal, a subscript or another call's result
        if root.id in ("self", "cls"):
            return None  # _called reads it or refuses it
        if root.id in local:
            return f".{target.attr}"
        found = scope[root.id] if root.id in scope else getattr(builtins, root.id, None)
        for attr in attrs:
            found = getattr(found, attr, None)
    else:
        return f"<call on {ast.unparse(target)}>"
    if found is None:
        return None  # _called refuses a name it can't find
    if isinstance(found, type) and issubclass(found, BaseException):
        return None  # read by _init_texts
    if isinstance(found, type) and _owned(found):
        if issubclass(found, enum.Enum | BaseModel):
            # Built from input, it says "'x' is not a valid Kind" or lists field names.
            return _qualified(found)
        return None  # a plain app class: _raised_texts reads its constructor
    if _own_code(found) is not None:
        # App code _called didn't follow: through a module-level instance.
        return f"app code through an instance, {_qualified(found)}"
    return _qualified(found)


def _fixed_arguments(node: ast.Call) -> bool:
    """A call given only literals (or nothing): it can't fail on what a request sends,
    and one that always failed would fail every test. Not for a method on a value,
    whose receiver is the input (`v.index(":")`)."""
    values = [*node.args, *(kw.value for kw in node.keywords)]
    return all(isinstance(v, ast.Constant) for v in values)


def _catches_value_error(handler: ast.ExceptHandler, scope: dict[str, object]) -> bool:
    """Whether an except clause catches ValueError (or everything above it)."""
    if handler.type is None:
        return True
    caught = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    for expr in caught:
        names = ast.unparse(expr).split(".")
        found = scope[names[0]] if names[0] in scope else getattr(builtins, names[0], None)
        for attr in names[1:]:
            found = getattr(found, attr, None)
        if isinstance(found, type) and issubclass(ValueError, found):
            return True
    return False


def _guarded_calls(tree: ast.AST, scope: dict[str, object]) -> set[int]:
    """Calls inside a `try` that catches ValueError: its handler says what happened,
    so the library's own message never reaches the response (the raise branch reads
    the handler's, and refuses a bare re-raise)."""
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try | ast.TryStar) and any(
            _catches_value_error(h, scope) for h in node.handlers
        ):
            for statement in node.body:
                guarded.update(id(n) for n in ast.walk(statement))
    return guarded


def _built_app_class(node: ast.Call, scope: dict[str, object], local: set[str]) -> type | None:
    """The plain app class a bare-name call builds (`Thing(value)`), if it is one."""
    target = node.func
    if not isinstance(target, ast.Name) or target.id in local:
        return None
    found = scope.get(target.id)
    if (
        isinstance(found, type)
        and _owned(found)
        and not issubclass(found, BaseException | enum.Enum | BaseModel)
    ):
        return found
    return None


def _constructor_texts(built: type, seen: set[object]) -> Iterator[str]:
    """What building an app class can raise: its own `__init__`, and a dataclass's
    `__post_init__`. A dataclass's generated `__init__` only assigns fields."""
    names = ["__post_init__"] if dataclasses.is_dataclass(built) else ["__init__"]
    for name in names:
        owner = next((k for k in built.__mro__ if name in vars(k)), None)
        if owner is None or not _owned(owner):
            continue
        method = _own_code(vars(owner)[name])
        if method is None:
            yield f"<unreadable {owner.__name__}.{name}>"
        else:
            yield from _raised_texts(method, built, seen)


#: Calls the sweep doesn't read through that can't put their own words in a 422:
#: none of them raises ValueError on a value the request sends. A name that starts
#: with a dot is a method on a value the sweep can't type, so it's allowed on any.
_QUIET_CALLS: dict[str, str] = {
    "builtins.all": "TypeError at worst",
    "builtins.any": "TypeError at worst",
    "builtins.bool": "calls __bool__; nothing here has one that raises",
    "builtins.dict.fromkeys": "TypeError at worst",
    "builtins.dict.get": "never raises on a hashable key",
    "builtins.getattr": "AttributeError, not ValueError",
    "builtins.isinstance": "TypeError at worst",
    "builtins.iter": "TypeError at worst",
    "builtins.len": "TypeError at worst",
    "builtins.list": "TypeError at worst",
    "builtins.next": "StopIteration, not ValueError",
    "builtins.ord": "TypeError for anything but one character",
    "builtins.set": "TypeError at worst",
    "builtins.set.add": "TypeError at worst",
    "builtins.str": "with one argument it calls __str__, which nothing here makes raise",
    "builtins.sum": "TypeError at worst",
    "builtins.tuple": "TypeError at worst",
    "datetime.datetime.now": "the server's clock, not the request",
    "json.load": "only a handle opened from a module-level Path: the app's own data file",
    "logging.Logger.warning": "logging reports its own errors instead of raising",
    "re.Pattern.fullmatch": "re.error, and only for a bad pattern",
    "re.Pattern.split": "re.error, and only for a bad pattern",
    "re.Pattern.sub": "re.error, and only for a bad pattern",
    "re.fullmatch": "re.error, and only for a bad pattern",
    "re.prefixmatch": "re.error, and only for a bad pattern",
    "re.search": "re.error, and only for a bad pattern",
    "re.sub": "re.error, and only for a bad pattern",
    "typing.cast": "returns its argument",
    "unicodedata.combining": "TypeError at worst",
    "unicodedata.normalize": "ValueError only for an unknown form, so only a literal form passes",
    ".add": "a set's add",
    ".append": "a list's append",
    ".astimezone": "a datetime's: OverflowError at the extremes, never ValueError",
    ".casefold": "a string's",
    ".date": "a datetime's",
    ".get": "a dict's or a ContextVar's get",
    ".isalpha": "a string's",
    ".isdigit": "a string's",
    ".items": "a dict's",
    ".join": "a string's join: TypeError at worst",
    ".lower": "a string's",
    ".quantize": "a Decimal's: InvalidOperation is an ArithmeticError, not a ValueError",
    ".register": "the LiveLink registry adding the app's own source modules",
    ".replace": "a string's replace(old, new) or a datetime's replace(tzinfo=...) only: a "
    "date's replace(year=...) can raise",
    ".setdefault": "a dict's",
    ".slots": "an insurance coverage's own slot list",
    ".split": "a string's",
    ".strip": "a string's",
    ".to_integral_value": "a Decimal's: InvalidOperation is an ArithmeticError",
    ".upper": "a string's",
    ".valid_kinds": "the LiveLink registry's own list of kinds",
    ".values": "a dict's",
}


def _one_argument(node: ast.Call, _tree: ast.AST, _scope: dict[str, object]) -> bool:
    return len(node.args) <= 1 and not node.keywords


def _replace_shape(node: ast.Call, _tree: ast.AST, _scope: dict[str, object]) -> bool:
    if node.keywords:
        return not node.args and [kw.arg for kw in node.keywords] == ["tzinfo"]
    return len(node.args) == 2


def _literal_form(node: ast.Call, _tree: ast.AST, _scope: dict[str, object]) -> bool:
    return bool(node.args) and isinstance(node.args[0], ast.Constant)


def _module_path_handle(node: ast.Call, tree: ast.AST, scope: dict[str, object]) -> bool:
    """`json.load(handle)` where `with SOME_PATH.open(...) as handle` opened a
    module-level Path, not one built from the request."""
    if len(node.args) != 1 or node.keywords or not isinstance(node.args[0], ast.Name):
        return False
    handle = node.args[0].id
    for statement in ast.walk(tree):
        if not isinstance(statement, ast.With):
            continue
        for item in statement.items:
            opened = item.context_expr
            if (
                isinstance(item.optional_vars, ast.Name)
                and item.optional_vars.id == handle
                and isinstance(opened, ast.Call)
                and isinstance(opened.func, ast.Attribute)
                and opened.func.attr == "open"
                and isinstance(opened.func.value, ast.Name)
                and isinstance(scope.get(opened.func.value.id), PurePath)
            ):
                return True
    return False


#: The entries that only hold in some shapes, checked at the call.
_QUIET_WHEN: dict[str, Callable[[ast.Call, ast.AST, dict[str, object]], bool]] = {
    "builtins.str": _one_argument,
    ".replace": _replace_shape,
    "unicodedata.normalize": _literal_form,
    "json.load": _module_path_handle,
}


def _quiet(foreign: str, node: ast.Call, tree: ast.AST, scope: dict[str, object]) -> bool:
    """Whether a call is on `_QUIET_CALLS`, in the shape its entry allows."""
    check = _QUIET_WHEN.get(foreign)
    return foreign in _QUIET_CALLS and (check is None or check(node, tree, scope))


def _message_texts(arg: ast.expr, scope: dict[str, object]) -> Iterator[str]:
    """The text an exception's message argument can hold."""
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        yield arg.value
    elif isinstance(arg, ast.JoinedStr):
        # A placeholder stays as `{expr}`: what it fills in can be a field name.
        yield "".join(
            part.value
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
            else "{" + ast.unparse(cast("ast.FormattedValue", part).value) + "}"
            for part in arg.values
        )
    elif isinstance(arg, ast.Name) and isinstance(scope.get(arg.id), str):
        yield cast("str", scope[arg.id])
    elif (
        isinstance(arg, ast.Subscript)
        and isinstance(arg.value, ast.Name)
        and isinstance(table := scope.get(arg.value.id), dict)
        and all(isinstance(v, str) for v in cast("dict[object, object]", table).values())
    ):
        # A lookup in a table of messages: any of them can come out.
        yield from cast("dict[object, str]", table).values()
    else:
        yield f"<unreadable {ast.unparse(arg)}>"


def _exception_class(
    call: ast.Call, scope: dict[str, object], local: set[str]
) -> type[BaseException] | None:
    """The exception class a call builds (builtin, the app's or a library's), or None."""
    attrs: list[str] = []
    root: ast.expr = call.func
    while isinstance(root, ast.Attribute):
        attrs.insert(0, root.attr)
        root = root.value
    if not isinstance(root, ast.Name) or root.id in local:
        return None
    found = scope[root.id] if root.id in scope else getattr(builtins, root.id, None)
    for attr in attrs:
        if not isinstance(found, ModuleType | type):
            return None
        found = (
            getattr(found, attr, None)
            if isinstance(found, ModuleType)
            else inspect.getattr_static(found, attr, None)
        )
    if isinstance(found, type) and issubclass(found, BaseException):
        return found
    return None


def _init_texts(error: type[BaseException]) -> Iterator[str]:
    """The message an app exception writes for itself, or a reason it can't be read.

    Reads the app's own `__init__`: what it hands to `super().__init__` or
    `Base.__init__(self, ...)`, and what it sets as `self.message` / `self.args`.
    An argument it passes on untouched was read at the call. A class whose
    `__init__` isn't the app's takes its message from the call, read there.
    An app `__str__` is refused.
    """
    str_owner = next(k for k in error.__mro__ if "__str__" in vars(k))
    if _owned(str_owner):
        yield f"<unreadable message of {error.__name__}: {str_owner.__name__} has its own __str__>"
    init_owner = next(k for k in error.__mro__ if "__init__" in vars(k))
    if not _owned(init_owner):
        return
    init = vars(init_owner)["__init__"]
    try:
        source = inspect.getsource(init)
    except OSError, TypeError:
        yield f"<unreadable source of {init_owner.__name__}.__init__>"
        return
    func_def = cast("ast.FunctionDef", ast.parse(textwrap.dedent(source)).body[0])
    scope = cast("dict[str, object]", init.__globals__)
    a = func_def.args
    params = {p.arg for p in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg] if p}
    stored = {
        n.id for n in ast.walk(func_def) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    }
    # A parameter the __init__ never rewrites is the caller's text.
    passed_on = params - stored
    for node in ast.walk(func_def):
        message: list[ast.expr] = []
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "__init__"
        ):
            base = node.func.value
            keywords = [kw.value for kw in node.keywords]
            if isinstance(base, ast.Call) and ast.unparse(base.func) == "super":
                message = [*node.args, *keywords]
            elif isinstance(base, ast.Name):
                message = [*node.args[1:], *keywords]  # Base.__init__(self, ...)
        elif isinstance(node, ast.Assign):
            if any(ast.unparse(t) in ("self.message", "self.args") for t in node.targets):
                message = [node.value]
        for arg in message:
            inner = arg.value if isinstance(arg, ast.Starred) else arg
            if isinstance(inner, ast.Name) and inner.id in passed_on:
                continue
            yield from _message_texts(inner, scope)


def _call_texts(call: ast.Call, scope: dict[str, object]) -> Iterator[str]:
    """The text of a call's arguments; a message can go in by keyword too."""
    for arg in [*call.args, *(kw.value for kw in call.keywords)]:
        yield from _message_texts(arg, scope)


def _raised_texts(
    func: Callable[..., Any], owner: type, seen: set[object], handler: str | None = None
) -> Iterator[str]:
    """The text of everything a validator can raise, read through the code it calls.

    `handler` is a wrap validator's inner-schema callable, which isn't read here.
    """
    if func in seen:
        return
    seen.add(func)
    try:
        source = inspect.getsource(func)
    except OSError, TypeError:
        yield f"<unreadable source of {func.__qualname__}>"
        return
    tree = ast.parse(textwrap.dedent(source))
    imported, reasons = _local_imports(tree)
    yield from reasons
    # What the function imports itself shadows the module's names.
    scope = {**cast("dict[str, object]", getattr(func, "__globals__", {})), **imported}
    local = _local_names(tree.body[0])
    # The raise branch reads these, so the call branch leaves them alone.
    raised = {id(n.exc) for n in ast.walk(tree) if isinstance(n, ast.Raise) and n.exc}
    guarded = _guarded_calls(tree, scope)
    # The decorators ran at import; only the body runs on a request.
    head = cast("ast.FunctionDef", tree.body[0])
    guarded.update(id(n) for d in head.decorator_list for n in ast.walk(d))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == handler:
                continue
            reached = _called(node, scope, local, owner)
            if isinstance(reached, str):
                yield reached
            elif reached is not None:
                yield from _raised_texts(reached, owner, seen)
            elif id(node) not in guarded:
                built = _built_app_class(node, scope, local)
                if built is not None:
                    yield from _constructor_texts(built, seen)
                # A library's ValueError is a value_error too, in the library's words.
                foreign = _foreign_call(node, scope, local)
                # Literals only count for a resolved name: a method's receiver, or a
                # computed callable, can be the input itself.
                fixed = (
                    foreign is not None
                    and not foreign.startswith((".", "<"))
                    and _fixed_arguments(node)
                )
                if foreign is not None and not fixed and not _quiet(foreign, node, tree, scope):
                    yield f"<unreadable call {foreign}: it can raise its own message>"
            # An exception built anywhere can be raised later (an error factory).
            error = _exception_class(node, scope, local)
            if error is not None:
                if id(node) not in raised:
                    yield from _call_texts(node, scope)
                yield from _init_texts(error)
        elif isinstance(node, ast.Assert):
            # An assert's message reaches the banner too ("Assertion failed, ...").
            if node.msg is None:
                yield f"<unreadable assert without a message: {ast.unparse(node.test)}>"
            else:
                yield from _message_texts(node.msg, scope)
        elif isinstance(node, ast.Raise):
            if isinstance(node.exc, ast.Call):
                yield from _call_texts(node.exc, scope)
            else:
                exc = ast.unparse(node.exc) if node.exc is not None else "(re-raise)"
                yield f"<unreadable raise {exc}>"


def _annotation_parts(annotation: object) -> Iterator[object]:
    """Every type and Annotated extra a field's type holds, through Optional, list and aliases."""
    if isinstance(annotation, TypeAliasType):
        yield from _annotation_parts(annotation.__value__)
        return
    yield annotation
    if typing.get_origin(annotation) is Annotated:
        meta = cast("tuple[object, ...]", getattr(annotation, "__metadata__", ()))
        yield from meta
        yield from _annotation_parts(typing.get_args(annotation)[0])
        return
    for arg in typing.get_args(annotation):
        yield from _annotation_parts(arg)


def _annotation_models(annotation: object) -> Iterator[type[BaseModel]]:
    """The models a field's type names, through Optional, list and the like."""
    for part in _annotation_parts(annotation):
        if isinstance(part, type) and issubclass(part, BaseModel):
            yield part


def _nested_models(bodies: dict[str, type[BaseModel]]) -> dict[str, type[BaseModel]]:
    """Every model a body holds in a field, at any depth, that isn't a body itself."""
    found: dict[str, type[BaseModel]] = {}
    queue = list(bodies.values())
    while queue:
        model = queue.pop()
        for field in model.model_fields.values():
            for held in _annotation_models(field.annotation):
                if held in bodies.values() or held in found.values():
                    continue
                kept = found.setdefault(held.__name__, held)
                assert kept is held, f"two nested models named {held.__name__}: {kept} and {held}"
                queue.append(held)
    return found


#: Annotated validators the sweep reads through, by the mode they run in.
_ANNOTATED_VALIDATORS: dict[type, str] = {
    AfterValidator: "after",
    BeforeValidator: "before",
    PlainValidator: "plain",
    WrapValidator: "wrap",
}

#: Library types with a schema of their own whose message is already plain words.
#: EmailStr says "value is not a valid email address: <email-validator's reason>".
#: (A class at runtime; its stub is an Annotated alias.)
_PLAIN_LIBRARY_TYPES: tuple[type, ...] = (cast("type", EmailStr),)


def _handler_name(func: Callable[..., Any], mode: str) -> str | None:
    """A wrap validator's `handler` parameter: what it raises is the inner schema's, read there."""
    if mode != "wrap":
        return None
    params = list(inspect.signature(func).parameters)
    return params[1] if len(params) > 1 else None


def _validator_texts(func: object, mode: str, owner: type) -> Iterator[str]:
    """What one validator function can say, or why it can't be read."""
    own = _own_code(func)
    if own is None or own.__name__ == "<lambda>":
        yield f"<unreadable validator {func!r}>"
        return
    validator = cast("Callable[..., Any]", func)
    yield from _raised_texts(validator, owner, set(), _handler_name(validator, mode))


def _field_parts_texts(model: type[BaseModel]) -> Iterator[str]:
    """The Annotated validators on every field, and a refusal for a type that checks itself."""
    for name, field in model.model_fields.items():
        for part in [*field.metadata, *_annotation_parts(field.annotation)]:
            mode = _ANNOTATED_VALIDATORS.get(type(part))
            if mode is not None:
                validator = cast("AfterValidator", part)
                yield from _validator_texts(validator.func, mode, model)
            elif isinstance(part, type) and issubclass(part, BaseModel):
                continue  # read as a model of its own
            elif isinstance(part, type) and issubclass(part, _PLAIN_LIBRARY_TYPES):
                continue
            elif hasattr(part, "__get_pydantic_core_schema__"):
                yield f"<unreadable {model.__name__}.{name}: {part!r} builds its own schema>"
            elif isinstance(part, type) and (dataclasses.is_dataclass(part) or is_typeddict(part)):
                yield f"<unreadable {model.__name__}.{name}: {part!r} isn't a model the sweep reads>"


def _texts_of(model: type[BaseModel]) -> list[str]:
    """Every message a model's validators can raise: model and field rules, Annotated ones too."""
    texts: list[str] = []
    decorators = model.__pydantic_decorators__
    for decorator in [*decorators.model_validators.values(), *decorators.field_validators.values()]:
        texts.extend(_validator_texts(decorator.func, decorator.info.mode, model))
    for old_style in [*decorators.validators, *decorators.root_validators]:
        texts.append(f"<unreadable pydantic v1 validator {old_style} on {model.__name__}>")
    post_init = next((k for k in model.__mro__ if "model_post_init" in vars(k)), None)
    if post_init is not None and _owned(post_init):
        texts.append(f"<unreadable model_post_init on {post_init.__name__}>")
    texts.extend(_field_parts_texts(model))
    return texts


def _messages() -> list[tuple[str, str]]:
    bodies = _body_models()
    models = {**_nested_models(bodies), **bodies}
    return [(name, text) for name, model in sorted(models.items()) for text in _texts_of(model)]


def test_the_sweep_sees_the_validators_it_is_about() -> None:
    """An empty sweep would pass, so pin texts it has to find.

    The fuel and link-flag rules live in helpers the validators call, so they
    prove the sweep reads through a call. The temp id rule is raised in place.
    """
    found = set(_messages())
    assert {
        ("FuelRecordCreate", FILL_UP_NEEDS_READING),
        ("FuelRecordCreate", FILL_UP_NEEDS_AMOUNT),
        ("ServiceLineItemCreate", LINK_NEEDS_FLAG["recall_id"]),
        ("ServiceLineItemCreate", LINK_NEEDS_FLAG["warranty_id"]),
        ("ServiceLineItemCreate", LINE_ITEMS_MIXED_UP),
    } <= found
    models = {name for name, _ in found}
    assert {"ReminderCreate", "InsurancePolicyCreate", "VehicleCreate"} <= models
    # Nested only: a coverage under a policy vehicle, a reminder's recurrence.
    assert {"CoverageEntry", "RecurrenceSpec", "BrakeMeasurementCorner"} <= models
    # A body model that lives outside app.schemas (the fuel webhook's).
    assert "WebhookFuelPayload" in models
    # Field rules: a decorated one, a shared helper, and an Annotated one.
    assert {
        ("PolicyVehicleCreate", "A coverage is listed more than once"),
        ("VehicleUpdate", NULL_REFUSED),
        ("FuelRecordCreate", UNKNOWN_FUEL_TYPE),
        ("ReminderCreate", "Input should be greater than 0 once rounded to a tenth"),
    } <= found


def _problem(text: str) -> str | None:
    """Why a message can't go in front of a person as is, or None when it can."""
    if text.startswith("<unreadable"):
        return "the sweep can't read it"
    if SNAKE_NAME.search(text):
        return "it names a field the way code does"
    # A sentence, not a field's name with a rule after it ("title cannot be blank").
    if not text[:1].isupper():
        return "it starts with a lower case word"
    # A filled-in value can't be checked here, and a field name is what it usually is.
    if "{" in text:
        return "it fills in a value"
    return None


@pytest.mark.parametrize(("model", "text"), _messages())
def test_a_whole_body_message_names_no_field(model: str, text: str) -> None:
    problem = _problem(text)
    assert problem is None, f"{model} says {text!r}: {problem}"


# Probes: throwaway models, one per shape the sweep reads through or refuses.
# None of them is ever validated.

_THIS = sys.modules[__name__]


def _probe_helper() -> None:
    raise ValueError("Words from a module helper")


class _ProbeTools:
    @staticmethod
    def shout() -> None:
        raise ValueError("Words from another class")


class _ReadThrough(BaseModel):
    """The plain shapes the sweep reads through."""

    x: int = 0

    @model_validator(mode="before")
    @classmethod
    def _by_cls(cls, data: object) -> object:
        cls._class_rule()
        return data

    @model_validator(mode="after")
    def _by_self(self) -> Self:
        self._own_rule()
        _THIS._probe_helper()
        _ProbeTools.shout()
        assert self.x >= 0, "Words from an assert"
        return self

    @classmethod
    def _class_rule(cls) -> None:
        raise ValueError("Words from a class method")

    def _own_rule(self) -> None:
        raise ValueError("Words from a method")


def test_the_sweep_reads_through_every_call_shape() -> None:
    assert sorted(_texts_of(_ReadThrough)) == sorted(
        [
            "Words from a class method",
            "Words from a method",
            "Words from a module helper",
            "Words from another class",
            "Words from an assert",
        ]
    )


_PREBUILT = ValueError("Words nobody can read from here")


class _RaisesAName(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _PREBUILT


class _BareAssert(BaseModel):
    x: int = 0

    @model_validator(mode="after")
    def _rule(self) -> Self:
        assert self.x >= 0
        return self


class _CallsSuper(_ReadThrough):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        super()._own_rule()
        return self


class _CallsAMissingHelper(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _THIS._no_such_helper()
        return self


class _ProbeError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)


class _RaisesByKeyword(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _ProbeError(message="Words by keyword")


class _ImportsAHelper(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        from app.schemas.fuel import check_reading_and_amount

        check_reading_and_amount(**self.model_dump())
        return self


class _ImportsAModuleAs(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        import app.schemas.fuel as fuel_rules

        fuel_rules.check_reading_and_amount(**self.model_dump())
        return self


class _ImportsAPackage(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        # The local `app` is the package, not the FastAPI app this file imports.
        import app.schemas.fuel

        app.schemas.fuel.check_reading_and_amount(**self.model_dump())
        return self


class _CallsADeepHelper(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _THIS._ProbeTools.shout()
        return self


def _bad_dates() -> ValueError:
    return builtins.ValueError("Words from an error factory")


class _RaisesFromAFactory(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _bad_dates()


class _BakedError(ValueError):
    def __init__(self) -> None:
        super().__init__("Words baked into a class")


class _TemplateError(ValueError):
    def __init__(self, what: str) -> None:
        super().__init__(f"Words around {what}")


class _MessageError(ValueError):
    def __init__(self) -> None:
        super().__init__()
        self.message = "Words set as the message"


class _BaseInitError(ValueError):
    def __init__(self) -> None:
        ValueError.__init__(self, "Words through the base class")


class _PassOnError(ValueError):
    def __init__(self, *args: str) -> None:
        super().__init__(*args)


class _RaisesABakedError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _BakedError()


class _RaisesATemplateError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _TemplateError("Token")


class _RaisesAMessageError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _MessageError()


class _RaisesABaseInitError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _BaseInitError()


class _RaisesAPassOnError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _PassOnError("Words passed on")


_FUEL_TEXTS = [FILL_UP_NEEDS_READING, FILL_UP_NEEDS_AMOUNT]


@pytest.mark.parametrize(
    ("model", "texts"),
    [
        pytest.param(model, texts, id=model.__name__)
        for model, texts in [
            (_RaisesByKeyword, ["Words by keyword"]),
            (_RaisesFromAFactory, ["Words from an error factory"]),
            (_RaisesABakedError, ["Words baked into a class"]),
            (_RaisesATemplateError, ["Token", "Words around {what}"]),
            (_RaisesAMessageError, ["Words set as the message"]),
            (_RaisesABaseInitError, ["Words through the base class"]),
            (_RaisesAPassOnError, ["Words passed on"]),
            (_ImportsAHelper, _FUEL_TEXTS),
            (_ImportsAModuleAs, _FUEL_TEXTS),
            (_ImportsAPackage, _FUEL_TEXTS),
            (_CallsADeepHelper, ["Words from another class"]),
        ]
    ],
)
def test_the_sweep_reads_through_imports_keywords_and_chains(
    model: type[BaseModel], texts: list[str]
) -> None:
    assert sorted(_texts_of(model)) == sorted(texts)


def _says_nothing() -> None:
    """A module helper with nothing to raise, for the alias probe to shadow."""


class _CallsALocalAlias(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _says_nothing = _probe_helper  # shadows the module helper above
        _says_nothing()
        return self


def _make_closure_probe() -> type[BaseModel]:
    def rule() -> None:
        raise ValueError("Words from a closure")

    class _CallsAClosure(BaseModel):
        @model_validator(mode="after")
        def _rule(self) -> Self:
            rule()
            return self

    return _CallsAClosure


class _ImportsSomethingMissing(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        import app.no_such_module as rules  # pyright: ignore[reportMissingImports]  # the probe imports nothing on purpose

        rules.check()
        return self


class _ImportsRelatively(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        from . import _no_such_rules  # pyright: ignore[reportAttributeAccessIssue]  # the probe imports nothing on purpose

        _no_such_rules.check()
        return self


class _CallsAMissingMethod(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        self._no_such_rule()  # pyright: ignore[reportAttributeAccessIssue]  # the probe calls nothing on purpose
        return self


_rules = _ProbeTools  # a module name for the next probe's local to hide


class _CallsOnAHidingLocal(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _rules = {"a": "b"}
        _rules.get("a")
        return self


class _CallsAMissingDeepHelper(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _THIS._no_such_tools.shout()
        return self


class _BuildsAnOwnedClass(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _THIS._ProbeTools()
        return self


class _CallsThroughAField(BaseModel):
    name: str = ""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        self.name.strip()
        return self


class _StrError(ValueError):
    def __str__(self) -> str:
        return "Words nobody reads"


class _RaisesAStrError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _StrError("Words at the raise")


class _RewritingError(ValueError):
    def __init__(self, what: str) -> None:
        what = what + " for stored_value"
        super().__init__(what)


class _RaisesARewritingError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _RewritingError("Words at the raise")


# An app exception whose __init__ has no source to read.
_UNSOURCED: dict[str, Any] = {"__name__": __name__}
exec(
    "class _UnsourcedError(ValueError):\n"
    "    def __init__(self):\n"
    "        super().__init__('Words nobody can read')\n",
    _UNSOURCED,
)
_UnsourcedError = cast("type[ValueError]", _UNSOURCED["_UnsourcedError"])


class _RaisesAnUnsourcedError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _UnsourcedError()


class _CallsThroughAClassVar(BaseModel):
    tools: ClassVar[type[_ProbeTools]] = _ProbeTools

    @model_validator(mode="after")
    def _rule(self) -> Self:
        self.tools.shout()
        return self


class _CallsDeepThroughAField(BaseModel):
    x: int = 0

    @model_validator(mode="after")
    def _rule(self) -> Self:
        self.x.real.bit_length()
        return self


@pytest.mark.parametrize(
    "model",
    [
        _RaisesAName,
        _BareAssert,
        _CallsSuper,
        _CallsAMissingHelper,
        _CallsALocalAlias,
        _make_closure_probe(),
        _ImportsSomethingMissing,
        _ImportsRelatively,
        _CallsAMissingMethod,
        _CallsOnAHidingLocal,
        _CallsAMissingDeepHelper,
        _BuildsAnOwnedClass,
        _CallsThroughAField,
        _CallsThroughAClassVar,
        _RaisesAStrError,
        _RaisesARewritingError,
        _RaisesAnUnsourcedError,
        _CallsDeepThroughAField,
    ],
    ids=lambda m: m.__name__,
)
def test_the_sweep_refuses_what_it_cant_read(model: type[BaseModel]) -> None:
    texts = _texts_of(model)
    assert any(text.startswith("<unreadable") for text in texts), texts


def test_two_body_models_with_one_name_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    """A name that maps to two different models would pick one by import order."""

    class FuelRecordCreate(BaseModel):
        pass

    impostor = ModuleType("app._probe_impostor")
    vars(impostor)["FuelRecordCreate"] = FuelRecordCreate
    monkeypatch.setitem(sys.modules, impostor.__name__, impostor)
    with pytest.raises(AssertionError, match="FuelRecordCreate"):
        _body_models()


# Field rule probes: the shapes a field's own validator comes in.


def _after_rule(value: object) -> object:
    raise ValueError("Words from an after validator")


def _before_rule(value: object) -> object:
    raise ValueError("Words from a before validator")


def _plain_rule(value: object) -> object:
    raise ValueError("Words from a plain validator")


def _wrap_rule(value: object, handler: Callable[[object], object]) -> object:
    if value == "":
        raise ValueError("Words from a wrap validator")
    return handler(value)


def _aliased_rule(value: object) -> object:
    raise ValueError("Words from an aliased validator")


type _AliasedFigure = Annotated[int, AfterValidator(_aliased_rule)]


class _FieldRules(BaseModel):
    """Every field rule shape the sweep reads through."""

    a: Annotated[int, AfterValidator(_after_rule)] = 0
    b: Annotated[int, BeforeValidator(_before_rule)] | None = None
    c: list[Annotated[int, PlainValidator(_plain_rule)]] = []
    d: Annotated[str, WrapValidator(_wrap_rule)] = ""
    e: _AliasedFigure | None = None
    f: int | None = None
    g: str = ""

    _no_null = reject_null("f")

    @field_validator("g")
    @classmethod
    def _decorated(cls, value: str) -> str:
        raise ValueError("Words from a field validator")

    @field_validator("g", mode="wrap")
    @classmethod
    def _decorated_wrap(cls, value: str, handler: Callable[[str], str]) -> str:
        if not value:
            raise ValueError("Words from a wrap field validator")
        return handler(value)


def test_the_sweep_reads_every_field_rule_shape() -> None:
    assert sorted(_texts_of(_FieldRules)) == sorted(
        [
            "Words from an after validator",
            "Words from a before validator",
            "Words from a plain validator",
            "Words from a wrap validator",
            "Words from an aliased validator",
            NULL_REFUSED,
            "Words from a field validator",
            "Words from a wrap field validator",
        ]
    )


class _FieldRuleNamingAField(BaseModel):
    """The mutant: a field rule that says a field's code name."""

    fuel_type_used: str = ""

    @field_validator("fuel_type_used")
    @classmethod
    def _rule(cls, value: str) -> str:
        raise ValueError("fuel_type_used is not a fuel the app knows")


def test_a_field_rule_that_names_a_field_fails_the_sweep() -> None:
    assert [_problem(text) for text in _texts_of(_FieldRuleNamingAField)] == [
        "it names a field the way code does"
    ]


class _SelfChecking:
    """A type that builds its own schema, so its messages come from code the sweep can't see."""

    @classmethod
    def __get_pydantic_core_schema__(cls, source: object, handler: object) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(cls._check)

    @staticmethod
    def _check(value: object) -> object:
        raise ValueError("custom_type says no")


@dataclasses.dataclass
class _ProbeDataclass:
    x: int = 0

    def __post_init__(self) -> None:
        raise ValueError("dataclass_rule says no")


class _ProbeTypedDict(TypedDict):
    x: int


class _ValidatesWithALambda(BaseModel):
    x: Annotated[int, AfterValidator(lambda v: v)] = 0


class _ValidatesWithLibraryCode(BaseModel):
    x: Annotated[str, AfterValidator(str.strip)] = ""


class _HoldsASelfCheckingType(BaseModel):
    x: _SelfChecking | None = None


class _HoldsASelfCheckingMarker(BaseModel):
    x: Annotated[int, _SelfChecking()] = 0


class _HoldsADataclass(BaseModel):
    x: list[_ProbeDataclass] = []


class _HoldsATypedDict(BaseModel):
    x: _ProbeTypedDict | None = None


class _PostInits(BaseModel):
    def model_post_init(self, context: object, /) -> None:
        raise ValueError("post_init says no")


class _WrapCallsALocal(BaseModel):
    x: int = 0

    @field_validator("x", mode="wrap")
    @classmethod
    def _rule(cls, value: int, handler: Callable[[int], int]) -> int:
        check = handler
        return check(value)


with warnings.catch_warnings():
    warnings.simplefilter("ignore")  # pydantic warns on the v1 decorator, which is the point

    class _OldStyleValidator(BaseModel):
        x: int = 0

        @validator("x")
        @classmethod
        def _rule(cls, value: int) -> int:
            raise ValueError("Words from a v1 validator")


@pytest.mark.parametrize(
    "model",
    [
        _ValidatesWithALambda,
        _ValidatesWithLibraryCode,
        _HoldsASelfCheckingType,
        _HoldsASelfCheckingMarker,
        _HoldsADataclass,
        _HoldsATypedDict,
        _PostInits,
        _WrapCallsALocal,
        _OldStyleValidator,
    ],
    ids=lambda m: m.__name__,
)
def test_the_sweep_refuses_a_field_rule_it_cant_read(model: type[BaseModel]) -> None:
    texts = _texts_of(model)
    assert any(text.startswith("<unreadable") for text in texts), texts


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("title cannot be blank", "it starts with a lower case word"),
        ("Words around {what}", "it fills in a value"),
        ("A title can't be blank.", None),
    ],
)
def test_what_the_sweep_holds_a_message_to(text: str, problem: str | None) -> None:
    assert _problem(text) == problem


# Library call probes: a parser's ValueError reaches the response in its own words
# ("invalid literal for int() with base 10: 'x'") unless the validator catches it.


class _ParsesWithInt(BaseModel):
    """The mutant the brief names: int(v), uncaught."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return str(int(value))


class _ParsesEverything(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        float(value)
        Decimal(value)
        date.fromisoformat(value)
        datetime.strptime(value, "%Y")
        json.loads(value)
        uuid.UUID(value)
        re.compile(value)
        ZoneInfo(value)
        value.index(":")
        return value


def test_an_uncaught_int_fails_the_sweep() -> None:
    assert [_problem(text) for text in _texts_of(_ParsesWithInt)] == ["the sweep can't read it"]


def test_the_sweep_refuses_every_parser_left_uncaught() -> None:
    refused = sorted(t for t in _texts_of(_ParsesEverything) if t.startswith("<unreadable call"))
    named = [t.removeprefix("<unreadable call ").split(":")[0] for t in refused]
    assert sorted(named) == sorted(
        [
            "builtins.float",
            "decimal.Decimal",
            "datetime.date.fromisoformat",
            "datetime.datetime.strptime",
            "json.loads",
            "uuid.UUID",
            "re.compile",
            "zoneinfo.ZoneInfo",
            ".index",
        ]
    )


class _CatchesItsParse(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            return str(int(value))
        except TypeError, ValueError:
            raise ValueError("Words from a caught parse") from None


class _CatchesTheWrongError(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            return str(int(value))
        except TypeError:
            raise ValueError("Words that miss the ValueError") from None


class _ParsesALiteral(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        if int("5") > len(value):
            raise ValueError("Words after a literal parse")
        return value


@pytest.mark.parametrize(
    ("model", "texts"),
    [
        pytest.param(_CatchesItsParse, ["Words from a caught parse"], id="caught"),
        pytest.param(_ParsesALiteral, ["Words after a literal parse"], id="literal"),
    ],
)
def test_a_parse_that_cant_reach_the_response_passes(
    model: type[BaseModel], texts: list[str]
) -> None:
    assert _texts_of(model) == texts


def test_a_parse_caught_as_the_wrong_error_still_fails() -> None:
    texts = _texts_of(_CatchesTheWrongError)
    assert any(t.startswith("<unreadable call builtins.int") for t in texts), texts


# Round 4 probes: a computed callable, an app class built from input, and the
# allowlist entries that only hold in some shapes.

_PROBE_RULES: dict[str, Callable[[], None]] = {"a": _probe_helper}


class _ProbeKind(enum.Enum):
    CAR = "car"


class _ProbeModel(BaseModel):
    kind: str


class _ProbeBuilt:
    """A plain app class: building it runs its __init__."""

    def __init__(self, value: str) -> None:
        if not value:
            raise ValueError("Words from a built class")


@dataclasses.dataclass
class _ProbeRecord:
    value: str

    def __post_init__(self) -> None:
        if not self.value:
            raise ValueError("Words from a dataclass's post init")


class _CallsAGetattrResult(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        getattr(value, "index")(":")
        return value


class _CallsATableEntry(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _PROBE_RULES[value]()
        return value


class _BuildsAnEnumFromInput(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return _ProbeKind(value).value


class _BuildsAModelFromInput(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return _ProbeModel(kind=value).kind


class _DecodesBytes(BaseModel):
    x: bytes = b""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: bytes) -> bytes:
        str(value, "utf-8")
        return value


class _BuildsADictFromInput(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        dict(cast("Any", value))
        return value


class _ReplacesAYear(BaseModel):
    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        return None if value is None else value.replace(year=2029)


class _NormalizesWithAnInputForm(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return unicodedata.normalize(cast("Any", value), "text")


class _LoadsJsonFromInput(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        json.load(cast("Any", value))
        return value


@pytest.mark.parametrize(
    "model",
    [
        _CallsAGetattrResult,
        _CallsATableEntry,
        _BuildsAnEnumFromInput,
        _BuildsAModelFromInput,
        _DecodesBytes,
        _BuildsADictFromInput,
        _ReplacesAYear,
        _NormalizesWithAnInputForm,
        _LoadsJsonFromInput,
    ],
    ids=lambda m: m.__name__,
)
def test_the_sweep_refuses_a_call_that_can_raise_on_input(model: type[BaseModel]) -> None:
    texts = _texts_of(model)
    assert any(text.startswith("<unreadable call") for text in texts), texts


_PROBE_DATA = Path(__file__)


class _QuietShapes(BaseModel):
    """The shapes of those calls that stay quiet."""

    x: str = ""
    when: datetime | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        str(len(value))
        value.replace("-", " ")
        unicodedata.normalize("NFKD", value)
        _ProbeKind("car")
        try:
            _ProbeKind(value)
        except ValueError:
            raise ValueError("Words for a kind the app doesn't know") from None
        with _PROBE_DATA.open(encoding="utf-8") as handle:
            json.load(handle)
        return value

    @field_validator("when")
    @classmethod
    def _naive(cls, value: datetime | None) -> datetime | None:
        return None if value is None else value.replace(tzinfo=None)


class _BuildsAppClasses(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _ProbeBuilt(value)
        _ProbeRecord(value)
        return value


def test_the_quiet_shapes_of_those_calls_pass() -> None:
    assert _texts_of(_QuietShapes) == ["Words for a kind the app doesn't know"]


def test_the_sweep_reads_an_app_class_it_builds() -> None:
    assert sorted(_texts_of(_BuildsAppClasses)) == [
        "Words from a built class",
        "Words from a dataclass's post init",
    ]
