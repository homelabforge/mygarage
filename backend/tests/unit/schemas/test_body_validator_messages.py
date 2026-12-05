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
the message of every ValueError or AssertionError each one raises or builds (an
error factory too), following the app code it calls. Any other exception is a
500, and its words never reach a person. A field type that builds its own schema
is refused, apart from `_PLAIN_LIBRARY_TYPES`.

The read fails closed: `_Walker` has a rule for every statement and expression it
lets through, and refuses anything else with a reason. App code is read: a call,
an app exception's `__init__` chain (`_init_texts`), an app class's constructor
(`_constructor_texts`), a property getter, and the dunders syntax calls (`==`,
`in`, an f-string) on every app class a value can be (`_Context`). A library
or builtin call (`int(v)`, `date.fromisoformat(v)`) would put the library's own
words in the 422, so one is refused unless it's in `_QUIET_CALLS` (in the shape
`_QUIET_WHEN` allows), is a named callable given only literals, or sits in a
`try` that catches ValueError. So is building an app Enum, model or pydantic
dataclass ("'x' is not a valid Kind"), an operator that can raise on its value
(a divisor from the request), and an unpacking whose length it can't prove. The
probes at the bottom list each shape it reads through and each one it refuses.
"""

import annotationlib
import ast
import builtins
import collections
import collections.abc
import contextlib
import copy
import dataclasses
import enum
import functools
import importlib
import inspect
import json
import logging
import operator
import pickle
import pprint
import re
import sys
import textwrap
import types
import typing
import unicodedata
import uuid
import warnings
from collections.abc import Callable, Iterable, Iterator
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path, PurePath, PurePosixPath
from types import ModuleType
from typing import Annotated, Any, ClassVar, Self, TypeAliasType, TypedDict, cast, is_typeddict
from zoneinfo import ZoneInfo

import pytest
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    PlainSerializer,
    PlainValidator,
    PrivateAttr,
    ValidationInfo,
    WrapSerializer,
    WrapValidator,
    computed_field,
    field_serializer,
    field_validator,
    model_validator,
    validator,
)
from pydantic.dataclasses import dataclass as pydantic_dataclass
from pydantic.dataclasses import is_pydantic_dataclass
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

    A cached one (`functools.cache`, `lru_cache`) is read through to the
    function it wraps, since the cache adds no code of its own. Any other
    wrapper is read as itself: its own code runs too.
    """
    func = getattr(target, "__func__", target)
    while isinstance(func, functools._lru_cache_wrapper):  # noqa: SLF001  # the cache's type isn't public
        func = func.__wrapped__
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


class _Target(typing.NamedTuple):
    """Something a call or a callback resolves to, and the class its `self` or `cls`
    means (None for the class the walker reads for)."""

    obj: object
    owner: type | None = None
    #: What it was read off, when that read runs its descriptor: an object, or a class.
    read_off: object = None


class _Built:
    """An instance of an app class built right where it's used: `Key()`."""

    def __init__(self, kind: type) -> None:
        self.kind = kind


def _called(
    node: ast.Call, scope: dict[str, object], local: set[str], owner: type
) -> _Target | str | None:
    """What a call's function resolves to, a reason it can't be resolved, or None.

    Resolves a bare name (a module name or a builtin), `self.x` / `cls.x`, and a
    chain through modules and classes (`module.func()`, `module.Class.method()`).
    Refuses a call to a local or closure name, `self.x()` that isn't there, a
    method on a field's value (`self.x.y()`, even `self.vin.strip()`), `super().x()`,
    a local that hides an owned module or class, and a chain that stops resolving
    inside owned code. Anything else (a method on a value, a call on a computed
    callable) goes to `_Walker.foreign`. What it resolves to goes to `_Walker.invoke`.
    """
    target = node.func
    if isinstance(target, ast.Name):
        if target.id in local:
            return None  # Walker.call_local follows it
        if target.id not in scope and not hasattr(builtins, target.id):
            return f"<unreadable call to {target.id}, which isn't a module name>"
        return _Target(scope[target.id] if target.id in scope else getattr(builtins, target.id))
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
        stored = inspect.getattr_static(owner, attrs[0], _UNKNOWN)
        if stored is _UNKNOWN:
            return f"<unreadable call {ast.unparse(target)}, which isn't on {owner.__name__}>"
        if root.id == "self" and _own_code(stored) is None and not _resolvable(stored):
            return None  # a library method on the input: Walker.method judges it
        # `self.x` is read off an instance, `cls.x` off the class.
        return _Target(stored, owner, owner if root.id == "cls" else _AN_INSTANCE)
    if root.id in local:
        # A local value's method is skipped, unless the local hides owned code.
        hidden = scope.get(root.id)
        if isinstance(hidden, ModuleType | type) and _owned(hidden):
            return f"<unreadable call {ast.unparse(target)}, a local hides {root.id}>"
        return None
    found = scope[root.id] if root.id in scope else getattr(builtins, root.id, None)
    container: object = None
    for attr in attrs:
        if not isinstance(found, ModuleType | type):
            return None  # a method on a value: Walker.method
        owned = _owned(found)
        container = found
        if isinstance(found, ModuleType) or not owned:
            found = getattr(found, attr, None)
        else:
            found = inspect.getattr_static(found, attr, None)
        if found is None:
            return f"<unreadable call {ast.unparse(target)}>" if owned else None
    if isinstance(container, type) and _owned(container):
        return _Target(found, container, container)
    return _Target(found)


#: Stands for "read off an instance" when the instance itself isn't at hand (`self`).
_AN_INSTANCE = object()

_MODEL_DUMP = "pydantic.main.BaseModel.model_dump"

#: What a class holds for a method the sweep reads as one: a function (bound to the
#: object it's read off), a classmethod or staticmethod, a cached function.
_PLAIN_METHODS: tuple[type, ...] = (
    types.FunctionType,
    staticmethod,
    classmethod,
    functools._lru_cache_wrapper,  # noqa: SLF001  # the cache's type isn't public
)


def _resolvable(stored: object) -> bool:
    """Whether `_Walker.invoke` knows what calling `stored` runs, or why it can't: a
    partial, a class, a bound method, an app object, or an app descriptor."""
    if isinstance(stored, functools.partial | type) or inspect.ismethod(stored):
        return True
    return _owned(type(stored)) or _attribute_code(stored) is not None


def _qualified(obj: object) -> str:
    """A callable's dotted name, the key `_QUIET_CALLS` is looked up by."""
    target = obj if isinstance(obj, type) else getattr(obj, "__func__", obj)
    owner = getattr(target, "__self__", None)
    module = getattr(target, "__module__", None) or getattr(owner, "__module__", None)
    name = getattr(target, "__qualname__", None) or type(target).__qualname__
    return f"{module or 'builtins'}.{name}"


def _foreign_call(node: ast.Call, scope: dict[str, object], local: set[str]) -> str | None:
    """A name for a call nothing resolved: a method on a value the sweep can't type
    (".strip"), a call on a computed callable, or what an object's `__getattr__`
    hands back. Everything `_called` resolves goes to `_Walker.invoke` instead."""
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
    if _own_code(found) is not None:
        # App code nothing read: literals don't make it quiet, since its words go unread.
        return f"<app code it can't follow, {_qualified(found)}>"
    return _qualified(found)


def _arguments(call: ast.Call | None) -> list[ast.expr]:
    """What a call hands on: positional, keyword and splat values."""
    if call is None:
        return []
    return [*call.args, *(kw.value for kw in call.keywords)]


def _fixed_arguments(node: ast.Call) -> bool:
    """A call given only literals (or nothing): it can't fail on what a request sends,
    and one that always failed would fail every test. Not for a method on a value,
    whose receiver is the input (`v.index(":")`)."""
    values = [*node.args, *(kw.value for kw in node.keywords)]
    return all(isinstance(v, ast.Constant) for v in values)


def _resolved_types(expr: ast.expr, scope: dict[str, object]) -> list[type] | None:
    """The classes an `except` expression names, or None when one doesn't resolve."""
    caught = expr.elts if isinstance(expr, ast.Tuple) else [expr]
    found_types: list[type] = []
    for item in caught:
        names = ast.unparse(item).split(".")
        found = scope[names[0]] if names[0] in scope else getattr(builtins, names[0], None)
        for attr in names[1:]:
            found = getattr(found, attr, None)
        if not isinstance(found, type):
            return None
        found_types.append(found)
    return found_types


def _eager(node: ast.AST) -> Iterator[ast.AST]:
    """The nodes that run when `node` runs. A generator expression's body runs
    later, wherever it's consumed; only the first iterable is evaluated on the
    spot. (A lambda's body would too, but the walker refuses any lambda.)"""
    yield node
    if isinstance(node, ast.GeneratorExp):
        yield from _eager(node.generators[0].iter)
        return
    for child in ast.iter_child_nodes(node):
        yield from _eager(child)


def _caught_types(tree: ast.AST, scope: dict[str, object]) -> dict[int, list[type]]:
    """What each node's enclosing `try` blocks catch. Only the `try` body is covered;
    a handler, `else` or `finally` isn't. A handler naming something that doesn't
    resolve catches nothing, so it never guards."""
    caught: dict[int, list[type]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try | ast.TryStar):
            continue
        kinds: list[type] = []
        for handler in node.handlers:
            if handler.type is None:
                kinds.append(BaseException)
            else:
                kinds.extend(_resolved_types(handler.type, scope) or [])
        for statement in node.body:
            for inner in _eager(statement):
                caught.setdefault(id(inner), []).extend(kinds)
    return caught


def _bindings(
    func_def: ast.FunctionDef | ast.AsyncFunctionDef,
) -> dict[str, list[ast.AST]]:
    """Every name a function binds, with the node that binds it.

    A plain `x = <expr>` (or `x: T = <expr>`) is kept as the assignment, so it
    can be followed; any other binding is kept as itself.
    """
    found: dict[str, list[ast.AST]] = {}
    a = func_def.args
    for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg]:
        if arg is not None:
            found.setdefault(arg.arg, []).append(arg)
    for node in ast.walk(func_def):
        if node is func_def:
            continue
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name):
                found.setdefault(targets[0].id, []).append(node)
                continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            if not _plainly_assigned(node, func_def):
                found.setdefault(node.id, []).append(node)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            found.setdefault(node.name, []).append(node)
        elif isinstance(node, ast.ExceptHandler):
            if node.name:
                found.setdefault(node.name, []).append(node)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            for alias in node.names:
                found.setdefault(alias.asname or alias.name.split(".")[0], []).append(node)
    return found


def _plainly_assigned(name: ast.Name, func_def: ast.AST) -> bool:
    """Whether a stored name is the lone target of a plain assignment (kept as that)."""
    for node in ast.walk(func_def):
        if isinstance(node, ast.Assign) and node.targets == [name]:
            return True
        if isinstance(node, ast.AnnAssign) and node.target is name and node.value is not None:
            return True
    return False


#: Methods `dataclasses` writes for a class, which only compare, copy or assign fields.
_DATACLASS_METHODS = frozenset(
    {
        "__init__",
        "__repr__",
        "__eq__",
        "__lt__",
        "__le__",
        "__gt__",
        "__ge__",
        "__hash__",
        "__setattr__",
        "__delattr__",
        "__replace__",
        "__getstate__",
        "__setstate__",
    }
)


def _generated(cls: type, name: str, func: object) -> bool:
    """A method `dataclasses` or `namedtuple` wrote, which has no source to read."""
    func = inspect.unwrap(func) if callable(func) else func  # a dataclass __repr__ is wrapped
    code = getattr(func, "__code__", None)
    if code is None or not code.co_filename.startswith("<"):
        return False
    if dataclasses.is_dataclass(cls) and name in _DATACLASS_METHODS:
        return True
    return issubclass(cls, tuple) and hasattr(cls, "_fields")


def _safe_get(owner: object, attr: str) -> object:
    """`getattr(owner, attr)` when reading it can't run code, else _UNKNOWN.

    A plain value, a function or method (binding one runs nothing), and a
    property read off a class (that's the property itself) are taken. Any
    other descriptor's __get__, or a property on an instance, could run code.
    """
    stored = inspect.getattr_static(owner, attr, _UNKNOWN)
    if stored is _UNKNOWN:
        return _UNKNOWN
    binds = isinstance(stored, _BINDS) or (isinstance(owner, type) and isinstance(stored, property))
    if binds:
        return getattr(owner, attr, _UNKNOWN)
    if hasattr(type(stored), "__get__"):
        return _UNKNOWN
    return stored


#: What reading off a class or instance only binds: functions and methods, ours or
#: the builtins'. (`inspect.ismethoddescriptor` says yes to any object with a
#: `__get__`, an app descriptor too, so it can't be the test.)
_BINDS: tuple[type, ...] = (
    types.FunctionType,
    types.BuiltinFunctionType,
    types.MethodDescriptorType,
    types.ClassMethodDescriptorType,
    types.WrapperDescriptorType,
    types.MethodWrapperType,
    staticmethod,
    classmethod,
    # A partial binds like a function now, and a cached function like a method; a
    # bound method read off something hands back itself.
    types.MethodType,
    functools.partial,
    functools._lru_cache_wrapper,  # noqa: SLF001  # the cache's type isn't public
)


def _subclasses(kind: type) -> list[type]:
    """Every app subclass of `kind`, at any depth."""
    found: list[type] = []
    queue = [kind]
    while queue:
        # Unbound, so a metaclass's own subclasses are found too.
        for sub in type.__subclasses__(queue.pop()):
            if _owned(sub) and sub not in found:
                found.append(sub)
                queue.append(sub)
    return found


#: Library descriptors whose reads only fetch a value: an enum member's value or name.
_PLAIN_LIBRARY_DESCRIPTORS: tuple[type, ...] = (
    types.DynamicClassAttribute,
    # A field marked deprecated: its __get__ warns, then hands back the value.
    cast(
        "type",
        getattr(
            importlib.import_module("pydantic._internal._model_construction"),
            "_DeprecatedFieldDescriptor",
        ),
    ),
)


def _attribute_code(stored: object) -> Callable[..., Any] | str | None:
    """What reading an attribute stored as `stored` runs: an app getter or an app
    descriptor's `__get__` to read, a reason it can't be read, or None for a
    read that runs nothing of the app's (a value, a method, a library getter)."""
    # A computed field is a plain property on the class by then: pydantic unwraps
    # its decorator proxy when it builds the model.
    if isinstance(stored, property | functools.cached_property):
        return _getter(stored)
    kind = type(stored)
    definer = next((k for k in kind.__mro__ if "__get__" in vars(k)), None)
    if definer is None:
        return None
    if _owned(definer):
        # An app descriptor's own `__get__`, or one it inherits from an app base.
        code = _own_code(vars(definer)["__get__"])
        return code or f"{definer.__name__}'s __get__ can't be read"
    plain = (*_BINDS, types.MemberDescriptorType, types.GetSetDescriptorType)
    if isinstance(stored, (*plain, *_PLAIN_LIBRARY_DESCRIPTORS)):
        return None
    return f"a {kind.__name__} descriptor the sweep can't read"


def _getter(stored: object) -> Callable[..., Any] | None:
    """The app getter a property-like class attribute runs when it's read, or None."""
    if isinstance(stored, property):
        return _own_code(stored.fget)
    if isinstance(stored, functools.cached_property):
        return _own_code(stored.func)
    return None


def _defined(cls: type, name: str, kind: str) -> Iterator[tuple[Callable[..., Any] | str, type]]:
    """The app code a value of `cls` runs for `name`: a method (a dunder too) or a
    property's getter, from every app class up its chain. Library, generated and
    async code is left out: a sync validator never runs an async body."""
    if name == "*":
        for owner in cls.__mro__:
            if _owned(owner):
                for each in list(vars(owner)):
                    if _getter(vars(owner)[each]) is not None:
                        yield from _defined(cls, each, "property")
        return
    for owner in cls.__mro__:
        if name not in vars(owner) or not _owned(owner):
            continue
        stored = vars(owner)[name]
        if kind == "property":
            found = _attribute_code(stored)
            if isinstance(found, str):
                yield found, owner
                continue
            code = found
        elif isinstance(stored, property | functools.cached_property):
            code = None
        else:
            func = getattr(stored, "__func__", stored)
            code = None if _generated(owner, name, func) else _own_code(func)
        if code is not None and not inspect.iscoroutinefunction(code):
            yield code, owner


def _instance_attributes(cls: type) -> set[str]:
    """The names a value of `cls` holds: pydantic fields, annotations, slots, and
    whatever its own methods assign to `self.x`."""
    names: set[str] = {
        *getattr(cls, "model_fields", {}),
        *getattr(cls, "__private_attributes__", {}),
    }
    for owner in cls.__mro__:
        if not _owned(owner):
            continue
        names.update(annotationlib.get_annotations(owner, format=annotationlib.Format.FORWARDREF))
        if dataclasses.is_dataclass(owner):
            names.update(f.name for f in dataclasses.fields(owner))
        slots = vars(owner).get("__slots__", ())
        names.update([slots] if isinstance(slots, str) else slots)
        try:
            tree = ast.parse(textwrap.dedent(inspect.getsource(owner)))
        except OSError, TypeError, SyntaxError:
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Store)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
            ):
                names.add(node.attr)
    return names


def _serializes(model: type, seen: set[type] | None = None) -> bool:
    """Whether dumping a model runs app code: a serializer, a computed field's
    getter, or either on a model it holds (or a subclass of one)."""
    seen = set() if seen is None else seen
    if model in seen:
        return False
    seen.add(model)
    decorators = getattr(model, "__pydantic_decorators__", None)
    if decorators is None:
        return False
    if decorators.field_serializers or decorators.model_serializers:
        return True
    if getattr(model, "model_computed_fields", None):
        return True
    fields = getattr(model, "model_fields", {}).values()
    for field in fields:
        for part in [*field.metadata, *_annotation_parts(field.annotation)]:
            if isinstance(part, PlainSerializer | WrapSerializer):
                return True
            if isinstance(part, type) and issubclass(part, BaseModel):
                if any(_serializes(m, seen) for m in [part, *_subclasses(part)]):
                    return True
    return False


def _reaches_the_banner(error: type[BaseException]) -> bool:
    """Whether pydantic turns this exception into a 422 message. Anything else a
    validator raises is a 500, and its words never reach a person."""
    return issubclass(error, ValueError | AssertionError)


class _Context:
    """What one validator's read shares: the code already read, the app classes a
    value in it can be, and the names it used on values it couldn't type.

    A value can only be an app class the read code names, holds in a module-level
    value, gets back from app code (its return hint), or gets as input (the
    model's field types). Once the read is done, every such class's code for
    every name used on an untyped value is read too (`settle`), so a property or
    a dunder can't hide its words.
    """

    def __init__(self, roots: set[type]) -> None:
        self.seen: set[object] = set()
        self.classes: set[type] = set()
        # (method or property, name, the class it's on or None for any value)
        self.asked: set[tuple[str, str, type | None]] = set()
        self.done: set[tuple[str, str, type]] = set()
        for root in roots:
            self.note_hint(root)

    def note(self, obj: object) -> None:
        """Record the app classes a value is, or holds in a mapping or a collection at any
        depth (each visited once, by id). An app object's attributes are the over-read's
        to follow when it's handed on; what an iterator yields comes out untyped (B1)."""
        seen: set[int] = set()
        todo: list[object] = [obj]
        while todo:
            each = todo.pop()
            if id(each) in seen or isinstance(each, ModuleType) or inspect.isroutine(each):
                continue
            seen.add(id(each))
            if isinstance(each, type):
                if _owned(each):
                    self.classes.add(each)
                continue
            if _owned(type(each)):
                self.classes.add(type(each))
            if isinstance(each, collections.abc.Mapping):
                mapping = cast("collections.abc.Mapping[object, object]", each)
                todo.extend([*mapping.keys(), *mapping.values()])
            elif isinstance(each, collections.abc.Collection) and not isinstance(
                each, (*_FLAT, collections.abc.Iterator)
            ):
                todo.extend(cast("collections.abc.Collection[object]", each))

    def note_hint(self, hint: object) -> None:
        """Record the app classes a type hint names, at any depth."""
        if isinstance(hint, TypeAliasType):
            try:
                self.note_hint(hint.__value__)
            except NameError:
                # An alias naming a TYPE_CHECKING-only class: the class still exists
                # somewhere in the app, so it's found by name.
                for klass in _app_classes_named(_forward_names(hint)):
                    self.note(klass)
            return
        if isinstance(hint, type):
            self.note(hint)
        for arg in typing.get_args(hint):
            self.note_hint(arg)

    def candidates(self) -> set[type]:
        """The app classes a value can be: every one noted, and their app subclasses."""
        found = set(self.classes)
        # A class used as a value (`if Kind:`, `len(Kind)`) runs its metaclass's dunders.
        found.update(type(cls) for cls in self.classes if _owned(type(cls)))
        queue = list(found)
        while queue:
            for sub in type.__subclasses__(queue.pop()):
                if _owned(sub) and sub not in found:
                    found.add(sub)
                    queue.append(sub)
        return found

    def settle(self) -> list[str]:
        """Read every candidate class's code for every name used on a value it could
        be: any candidate for an untyped value, the app subclasses among them for
        one typed (or `self`), since a subclass can override what the hint has."""
        out: list[str] = []
        while True:
            pending = [
                (kind, name, cls)
                for kind, name, base in sorted(self.asked, key=repr)
                for cls in sorted(self.candidates(), key=lambda c: c.__qualname__)
                if base is None or (cls is not base and base in cls.__mro__)
                if (kind, name, cls) not in self.done
            ]
            if not pending:
                return out
            for kind, name, cls in pending:
                self.done.add((kind, name, cls))
                for found, owner in _defined(cls, name, kind):
                    if isinstance(found, str):
                        out.append(f"<unreadable {owner.__name__}.{name}: {found}>")
                    else:
                        out.extend(_raised_texts(found, owner, self))


def _forward_names(alias: TypeAliasType) -> set[str]:
    """The names an alias's value refers to that don't resolve where it's defined."""
    try:
        value = annotationlib.call_evaluate_function(
            alias.evaluate_value, annotationlib.Format.FORWARDREF
        )
    except Exception:  # an alias that can't be evaluated even this way names nothing known
        return set()
    names: set[str] = set()
    todo: list[object] = [value]
    while todo:
        part = todo.pop()
        if isinstance(part, annotationlib.ForwardRef):
            names.add(part.__forward_arg__.rsplit(".", 1)[-1])
        elif isinstance(part, str):
            names.add(part.rsplit(".", 1)[-1])
        todo.extend(typing.get_args(part))
    return names


def _app_classes_named(names: set[str]) -> list[type]:
    """Every app class (in any loaded app module) with one of these names."""
    found: list[type] = []
    for module_name, module in list(sys.modules.items()):
        if not _followed(module_name):
            continue
        for obj in list(vars(module).values()):
            if isinstance(obj, type) and obj.__name__ in names and _owned(obj) and obj not in found:
                found.append(obj)
    return found


#: The dunders a piece of syntax calls on a value the sweep can't type.
_TRUTH = ("__bool__", "__len__")
_ITERATION = ("__iter__", "__next__", "__getitem__", "__len__", "__length_hint__")
_HASH = ("__hash__",)
#: A key or member looked up: hashed, then compared on a collision.
_KEYED = ("__hash__", "__eq__")
_TEXT = ("__format__", "__str__", "__repr__")
_COMPARED: dict[type[ast.cmpop], tuple[str, ...]] = {
    ast.Eq: ("__eq__",),
    ast.NotEq: ("__ne__", "__eq__"),
    ast.Lt: ("__lt__", "__gt__"),
    ast.LtE: ("__le__", "__ge__"),
    ast.Gt: ("__gt__", "__lt__"),
    ast.GtE: ("__ge__", "__le__"),
    ast.In: ("__contains__", *_ITERATION, *_KEYED),
    ast.NotIn: ("__contains__", *_ITERATION, *_KEYED),
    ast.Is: (),
    ast.IsNot: (),
}
_OPERATED: dict[type[ast.operator], str] = {
    ast.Add: "add",
    ast.Sub: "sub",
    ast.Mult: "mul",
    ast.MatMult: "matmul",
    ast.Div: "truediv",
    ast.FloorDiv: "floordiv",
    ast.Mod: "mod",
    ast.Pow: "pow",
    ast.LShift: "lshift",
    ast.RShift: "rshift",
    ast.BitOr: "or",
    ast.BitXor: "xor",
    ast.BitAnd: "and",
}
_UNARY: dict[type[ast.unaryop], tuple[str, ...]] = {
    ast.Not: _TRUTH,
    ast.USub: ("__neg__",),
    ast.UAdd: ("__pos__",),
    ast.Invert: ("__invert__",),
}
#: Operators that only raise TypeError (a code bug pyright catches) on the values
#: a body holds; the rest can raise on a value: a zero divisor, a negative shift.
_PLAIN_OPERATORS = (ast.Add, ast.Sub, ast.Mult, ast.BitOr, ast.BitXor, ast.BitAnd)
#: Builtins `_QUIET_CALLS` lets through that call a dunder on their argument.
_ORDER = ("__lt__", "__gt__")
#: The dunders each builtin calls on what it's given, so the app's versions are read
#: wherever a builtin is called or handed on. A typed app value it's given has every
#: method read anyway (`_Walker.received`); this is for an untyped one, which has no
#: closure. Every builtin is here or in `_NO_DUNDERS` (a meta-test checks).
_BUILTIN_DUNDERS: dict[str, tuple[str, ...]] = {
    "builtins.abs": ("__abs__",),
    "builtins.aiter": ("__aiter__",),
    "builtins.all": (*_ITERATION, *_TRUTH),
    "builtins.anext": ("__anext__",),
    "builtins.any": (*_ITERATION, *_TRUTH),
    "builtins.ascii": ("__repr__",),
    "builtins.bin": ("__index__",),
    "builtins.bool": _TRUTH,
    "builtins.bytearray": ("__bytes__", "__buffer__", "__index__", *_ITERATION),
    "builtins.bytes": ("__bytes__", "__buffer__", "__index__", *_ITERATION),
    "builtins.chr": ("__index__",),
    "builtins.complex": ("__complex__", "__float__", "__index__"),
    "builtins.delattr": ("__delattr__",),
    "builtins.dict": (*_ITERATION, "keys", "__getitem__", *_HASH),
    "builtins.dict.fromkeys": (*_ITERATION, *_HASH),
    "builtins.dir": ("__dir__",),
    "builtins.divmod": ("__divmod__", "__rdivmod__"),
    "builtins.enumerate": _ITERATION,
    "builtins.filter": (*_ITERATION, *_TRUTH),
    "builtins.float": ("__float__", "__index__"),
    "builtins.format": ("__format__",),
    "builtins.frozendict": (*_ITERATION, "keys", "__getitem__", *_HASH),
    "builtins.frozenset": (*_ITERATION, *_HASH),
    "builtins.getattr": ("__getattr__", "__getattribute__"),
    "builtins.hasattr": ("__getattr__", "__getattribute__"),
    "builtins.hash": _HASH,
    "builtins.hex": ("__index__",),
    "builtins.int": ("__int__", "__index__", "__trunc__"),
    "builtins.isinstance": ("__instancecheck__",),
    "builtins.issubclass": ("__subclasscheck__",),
    "builtins.iter": _ITERATION,
    "builtins.len": ("__len__",),
    "builtins.list": _ITERATION,
    "builtins.map": _ITERATION,
    "builtins.max": (*_ITERATION, *_ORDER),
    "builtins.memoryview": ("__buffer__",),
    "builtins.min": (*_ITERATION, *_ORDER),
    "builtins.next": ("__next__",),
    "builtins.oct": ("__index__",),
    "builtins.pow": ("__pow__", "__rpow__"),
    "builtins.print": _TEXT,
    "builtins.range": ("__index__",),
    "builtins.repr": ("__repr__",),
    "builtins.reversed": ("__reversed__", "__len__", "__getitem__"),
    "builtins.round": ("__round__",),
    "builtins.set": (*_ITERATION, *_HASH),
    "builtins.setattr": ("__setattr__",),
    "builtins.sorted": (*_ITERATION, *_ORDER),
    "builtins.str": _TEXT,
    "builtins.sum": (*_ITERATION, "__add__", "__radd__"),
    "builtins.tuple": _ITERATION,
    "builtins.zip": _ITERATION,
}
#: The dunders a builtin type's method calls on what it's handed (the items of an
#: iterable it's handed too), for an untyped value as `_BUILTIN_DUNDERS` is. Every
#: public method of the containers is here (a meta-test checks); `str`, `bytes` and
#: number methods only use their arguments' text or value, so they index at most.
_BUILTIN_METHOD_DUNDERS: dict[str, tuple[str, ...]] = {
    **{f"builtins.list.{m}": () for m in ("append", "clear", "copy", "reverse")},
    **{f"builtins.list.{m}": ("__index__",) for m in ("insert", "pop")},
    "builtins.list.extend": _ITERATION,
    **{
        f"builtins.{t}.{m}": ("__eq__", "__index__")
        for t in ("list", "tuple")
        for m in ("index", "count")
    },
    "builtins.list.remove": ("__eq__",),
    "builtins.list.sort": _ORDER,
    **{
        f"builtins.dict.{m}": _KEYED
        for m in ("get", "setdefault", "pop", "__contains__", "__getitem__")
    },
    "builtins.dict.update": (*_ITERATION, "keys", "__getitem__", *_KEYED),
    **{f"builtins.dict.{m}": () for m in ("keys", "values", "items", "copy", "clear", "popitem")},
    **{f"builtins.set.{m}": _KEYED for m in ("add", "discard", "remove", "__contains__")},
    **{f"builtins.set.{m}": () for m in ("pop", "clear", "copy")},
    **{
        f"builtins.{t}.{m}": (*_ITERATION, *_KEYED)
        for t in ("set", "frozenset")
        for m in (
            "update",
            "union",
            "intersection",
            "difference",
            "symmetric_difference",
            "issubset",
            "issuperset",
            "isdisjoint",
            "intersection_update",
            "difference_update",
            "symmetric_difference_update",
        )
        if hasattr(set if t == "set" else frozenset, m)
    },
    "builtins.frozenset.copy": (),
    "builtins.frozenset.__contains__": _KEYED,
    "builtins.str.format": (*_TEXT, "__getattr__", "__getattribute__", "__getitem__", "__index__"),
    "builtins.str.format_map": ("__getitem__", "__missing__", *_TEXT, "__getattr__", "__getitem__"),
    "builtins.bytes.join": ("__buffer__",),
    "builtins.bytearray.join": ("__buffer__",),
}
#: Untyped receivers: the builtin a dotted name on `_QUIET_CALLS` stands for.
_DOTTED_DUNDERS: dict[str, tuple[str, ...]] = {
    ".add": _KEYED,
    ".get": _KEYED,
    ".setdefault": _KEYED,
}
#: Builtin types whose methods only read their arguments' text or value.
_PLAIN_BUILTIN_TYPES = ("str", "bytes", "bytearray", "int", "float", "complex", "bool")


def _builtin_dunders(name: str) -> tuple[str, ...] | None:
    """The dunders a builtin (a function, a class, or a builtin type's method) calls
    on what it's handed, or None for one nobody sorted."""
    if name in _BUILTIN_DUNDERS:
        return _BUILTIN_DUNDERS[name]
    if name in _BUILTIN_METHOD_DUNDERS:
        return _BUILTIN_METHOD_DUNDERS[name]
    if name in _NO_DUNDERS:
        return ()
    parts = name.split(".")
    if len(parts) == 3 and parts[0] == "builtins" and parts[1] in _PLAIN_BUILTIN_TYPES:
        return ("__index__",)
    return None


#: Builtins that call no dunder of what they're given (or run code the walker judges
#: as a whole: `eval`, `exec`, `compile`, `open`, `__import__`).
_NO_DUNDERS = frozenset(
    {
        "builtins.__build_class__",
        "builtins.__import__",
        "builtins.__lazy_import__",
        "_frozen_importlib.BuiltinImporter",
        "builtins.breakpoint",
        "builtins.callable",
        "builtins.classmethod",
        "builtins.compile",
        "_sitebuiltins._Printer",
        "builtins.eval",
        "builtins.exec",
        "_sitebuiltins.Quitter",
        "builtins.globals",
        "_sitebuiltins._Helper",
        "builtins.id",
        "builtins.input",
        "builtins.locals",
        "builtins.object",
        "_io.open",
        "builtins.ord",
        "builtins.property",
        "builtins.sentinel",
        "builtins.slice",
        "builtins.staticmethod",
        "builtins.super",
        "builtins.type",
        "builtins.vars",
    }
)
#: Builtins that always hand back an int, so a numeric format spec fits what they return.
_INT_BUILTINS = (builtins.ord, builtins.len)


def _hint_types(hint: object) -> list[type] | None:
    """The classes a type hint allows, None dropped, or None when one isn't a class."""
    if isinstance(hint, TypeAliasType):
        try:
            return _hint_types(hint.__value__)
        except NameError:
            return None  # an alias naming a TYPE_CHECKING-only class
    origin = typing.get_origin(hint)
    if origin is Annotated:
        return _hint_types(typing.get_args(hint)[0])
    if origin in (typing.Union, types.UnionType):
        found: list[type] = []
        for arg in typing.get_args(hint):
            if arg is type(None):
                continue
            inner = _hint_types(arg)
            if inner is None:
                return None
            found.extend(inner)
        return found
    if hint is typing.Any or hint is object:
        return None
    if isinstance(origin, type):
        return [origin]
    if isinstance(hint, type):
        return [hint]
    return None


def _tuple_arity(hint: object) -> int | None:
    """How many items a fixed tuple hint holds (`tuple[str, int]` is 2), or None."""
    if typing.get_origin(hint) is not tuple:
        return None
    args = typing.get_args(hint)
    return None if not args or Ellipsis in args else len(args)


def _item_arity(hint: object) -> int | None:
    """How many items each element of an iterable hint holds, or None."""
    origin = typing.get_origin(hint)
    args = typing.get_args(hint)
    if origin is tuple and len(args) == 2 and args[1] is Ellipsis:
        return _tuple_arity(args[0])
    if isinstance(origin, type) and origin is not tuple and len(args) >= 1:
        if issubclass(origin, Iterable):
            return _tuple_arity(args[0])
    return None


def _return_hint(func: object) -> object:
    try:
        return typing.get_type_hints(func).get("return")
    except Exception:  # an annotation it can't evaluate is just unknown
        return None


#: A static value the sweep couldn't pin down.
_UNKNOWN = object()

#: The language's own defaults. What they call is spelled out by the syntax rules above
#: (`__format__` falls back on `__str__`, an attribute read runs a property's getter).
_ROOTS: tuple[type, ...] = (object, type)
#: Descriptors the language itself defines: binding a function, a property, a slot.
#: Each calls only what the attribute and assignment rules already read.
_LANGUAGE_DESCRIPTORS: tuple[type, ...] = (
    *_BINDS,
    property,
    types.MemberDescriptorType,
    types.GetSetDescriptorType,
)


def _hint_classes(hint: object, seen: set[int] | None = None) -> set[type]:
    """Every app class a type hint names, at any depth (`list[Part] | None` is Part)."""
    seen = set() if seen is None else seen
    if id(hint) in seen:
        return set()
    seen.add(id(hint))
    if isinstance(hint, TypeAliasType):
        try:
            return _hint_classes(hint.__value__, seen)
        except NameError:
            return set(_app_classes_named(_forward_names(hint)))
    if isinstance(hint, annotationlib.ForwardRef):
        return set(_app_classes_named({hint.__forward_arg__.rsplit(".", 1)[-1]}))
    if isinstance(hint, str):
        return set(_app_classes_named({hint.rsplit(".", 1)[-1]}))
    found: set[type] = set()
    if isinstance(hint, type) and _owned(hint):
        found.add(hint)
    for arg in typing.get_args(hint):
        found |= _hint_classes(arg, seen)
    return found


#: Collections that only hold characters, bytes or ints: nothing to look into.
_FLAT = (str, bytes, bytearray, memoryview, range)


def _held_values(value: object) -> list[object]:
    """What a value holds: a mapping's keys and values, a collection's items, and for
    an app object or a `SimpleNamespace` the attributes in its `vars()` and its slots.
    A library object's own attributes aren't walked (B5): logging's registry, say,
    holds every logger in the process and every filter on them."""
    held: list[object] = []
    if isinstance(value, collections.abc.Mapping):
        mapping = cast("collections.abc.Mapping[object, object]", value)
        held.extend([*mapping.keys(), *mapping.values()])
    elif isinstance(value, collections.abc.Collection) and not isinstance(value, _FLAT):
        held.extend(cast("collections.abc.Collection[object]", value))
    if not (_owned(type(value)) or isinstance(value, types.SimpleNamespace)):
        return held
    held.extend(getattr(value, "__dict__", {}).values())
    for klass in type(value).__mro__:
        slots = vars(klass).get("__slots__", ())
        for slot in [slots] if isinstance(slots, str) else slots:
            if slot not in ("__dict__", "__weakref__") and hasattr(value, slot):
                held.append(getattr(value, slot))
    return held


def _unreadable_iterator(value: object) -> str:
    return f"a {type(value).__name__} can't be looked into without using it up"


def _object_classes(obj: object, reasons: list[str]) -> set[type]:
    """The app classes a value is or holds, at any depth: an app class itself, an
    object's class, and whatever a mapping, a collection, an object's `vars()` or its
    slots hold, each visited once (by id). A module or a function holds no data here.
    An iterator can't be looked into without using it up: a reason is added."""
    found: set[type] = set()
    seen: set[int] = set()
    todo: list[object] = [obj]
    while todo:
        each = todo.pop()
        if id(each) in seen or isinstance(each, ModuleType) or inspect.isroutine(each):
            continue
        seen.add(id(each))
        if isinstance(each, type):
            if _owned(each):
                found.add(each)
            continue
        if _owned(type(each)):
            found.add(type(each))
        if isinstance(each, collections.abc.Iterator):
            reasons.append(_unreadable_iterator(each))
        elif not isinstance(each, _FLAT):
            todo.extend(_held_values(each))
    return found


def _attribute_hints(owner: type) -> list[object]:
    """The hints a class gives its fields and attributes: annotations (a dataclass's
    fields too), pydantic fields (a generic model's own, with its type filled in),
    computed fields, and what its properties hand back."""
    hints: list[object] = list(
        annotationlib.get_annotations(owner, format=annotationlib.Format.FORWARDREF).values()
    )
    hints.extend(field.annotation for field in getattr(owner, "model_fields", {}).values())
    computed = getattr(owner, "model_computed_fields", {})
    hints.extend(field.return_type for field in computed.values())
    for stored in list(vars(owner).values()):
        if isinstance(stored, property) and stored.fget is not None:
            hints.append(_return_hint(stored.fget))
        elif isinstance(stored, functools.cached_property):
            hints.append(_return_hint(stored.func))
    return hints


@functools.cache
def _body_writes(cls: type) -> frozenset[str]:
    """The names a class body assigns itself, read from its source."""
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(cls)))
    except OSError, TypeError, SyntaxError:
        return frozenset()
    head = tree.body[0] if tree.body else None
    if not isinstance(head, ast.ClassDef):
        return frozenset()
    names: set[str] = set()
    for statement in head.body:
        targets: list[ast.expr] = []
        if isinstance(statement, ast.Assign):
            targets = statement.targets
        elif isinstance(statement, ast.AnnAssign | ast.AugAssign):
            targets = [statement.target]
        for target in targets:
            names.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
    return frozenset(names)


def _closure(seeds: Iterable[type], reasons: list[str]) -> list[type]:
    """An app object's closure: its class, the classes its typed fields and attributes
    hold, what a class attribute holds (an app descriptor, a constant), its app
    metaclass and every app subclass, over and over."""
    found: dict[type, None] = {}
    todo = list(seeds)
    while todo:
        cls = todo.pop()
        if cls in found or not _owned(cls):
            continue
        found[cls] = None
        todo.extend(_subclasses(cls))
        todo.append(type(cls))
        for owner in cls.__mro__:
            if not _owned(owner):
                continue
            for hint in _attribute_hints(owner):
                todo.extend(_hint_classes(hint))
            written = _body_writes(owner)
            for name, stored in list(vars(owner).items()):
                # A dunder the class machinery wrote as data (pydantic's core schema)
                # isn't an attribute the object holds; one the class body writes is,
                # and so is any callable one (a decorator's method).
                dunder = name.startswith("__") and name.endswith("__")
                if not dunder or name in written or callable(stored):
                    todo.extend(_object_classes(stored, reasons))
    return sorted(found, key=lambda c: (c.__module__, c.__qualname__))


def _every_method(cls: type) -> Iterator[tuple[Callable[..., Any], type]]:
    """Every app method a value of `cls` has, from every app class up its chain: dunders
    and plain methods, property getters, setters and deleters (a computed field's too).
    Generated and async code is left out, as `_defined` leaves it out."""
    for owner in cls.__mro__:
        if not _owned(owner):
            continue
        for name, stored in list(vars(owner).items()):
            if isinstance(stored, property):
                parts: list[object] = [stored.fget, stored.fset, stored.fdel]
            elif isinstance(stored, functools.cached_property):
                parts = [stored.func]
            elif isinstance(stored, functools.partial):
                parts = [stored.func]
            elif isinstance(stored, _PLAIN_METHODS):
                func = getattr(stored, "__func__", stored)
                if _generated(owner, name, func) or func.__name__ == "__annotate__":
                    continue  # the compiler writes __annotate__: it only builds the hints
                parts = [func]
            else:
                continue  # a value: an app object's class is in the closure itself
            for part in parts:
                code = _own_code(part) if part is not None else None
                if code is not None and not inspect.iscoroutinefunction(code):
                    yield code, owner


def _library_dunder(cls: type, name: str) -> bool:
    """Whether `name` on a value of `cls` runs code that isn't the app's: a library's or
    a builtin type's, or one `dataclasses` wrote. The language's own defaults on
    `object` and `type` aren't counted: the syntax rules spell out what they call."""
    definer = next((k for k in cls.__mro__ if name in vars(k)), None)
    if definer is None or definer in _ROOTS or vars(definer)[name] is None:
        return False
    if not _owned(definer):
        return True
    stored = vars(definer)[name]
    func = getattr(stored, "__func__", stored)
    # One `dataclasses` wrote, or any other callable that isn't app code (a method a
    # decorator like `functools.total_ordering` wrote onto the class).
    return _generated(definer, name, func) or (callable(func) and _own_code(func) is None)


class _Walker:
    """Reads one function the way the sweep needs it, and fails what it can't read.

    Every statement and expression in the body has a rule here: it's read (a
    call through app code, a message, a dunder or property getter the app
    defines), it's understood to be quiet (a library call on `_QUIET_CALLS`, an
    operator that only raises TypeError), or it's refused with a reason. A
    node with no rule is refused, so a new shape fails until it gets one.
    """

    def __init__(
        self,
        func: Callable[..., Any],
        owner: type,
        ctx: _Context,
        handler: str | None,
        value_hint: tuple[str, object] | None = None,
    ) -> None:
        self.func = func
        self.owner = owner
        self.ctx = ctx
        self.handler = handler
        self.value_hint = value_hint
        self.out: list[str] = []
        # Filled in by run(), from the function's source.
        self.scope: dict[str, object] = {}
        self.tree: ast.AST = ast.Module(body=[], type_ignores=[])
        self.local: set[str] = set()
        self.bindings: dict[str, list[ast.AST]] = {}
        self.caught: dict[int, list[type]] = {}
        self.hints: dict[str, Any] = {}

    # Setup and output

    def run(self) -> list[str]:
        try:
            # From the code object: inspect would follow __wrapped__ past a wrapper.
            source = inspect.getsource(self.func.__code__)
        except OSError, TypeError:
            return [f"<unreadable source of {self.func.__qualname__}>"]
        tree = ast.parse(textwrap.dedent(source))
        head = tree.body[0]
        if not isinstance(head, ast.FunctionDef | ast.AsyncFunctionDef):
            return [f"<unreadable {self.func.__qualname__}: it isn't a def>"]
        imported, reasons = _local_imports(head)
        self.out.extend(reasons)
        # What the function imports itself shadows the module's names.
        self.scope = {
            **cast("dict[str, object]", getattr(self.func, "__globals__", {})),
            **imported,
        }
        self.tree = head
        self.local = _local_names(head)
        self.bindings = _bindings(head)
        self.caught = _caught_types(head, self.scope)
        try:
            self.hints = typing.get_type_hints(self.func)
        except Exception:  # an annotation it can't evaluate leaves that parameter untyped
            self.hints = {}
        if self.value_hint is not None and self.value_hint[0] not in self.hints:
            # An after validator's value is the field's own type by then.
            self.hints[self.value_hint[0]] = self.value_hint[1]
        for hint in self.hints.values():
            self.ctx.note_hint(hint)
        # Decorators and annotations ran at import; a default runs whenever the body
        # calls the parameter, so the app code a default mentions is read.
        for default in [*head.args.defaults, *head.args.kw_defaults]:
            for node in _mention_walk(default) if default is not None else ():
                for target in self.mentioned(node, frozenset()):
                    self.invoke_all(node, target.obj, target.owner)
        for statement in head.body:
            self.statement(statement)
        return self.out

    def refuse(self, node: ast.AST, why: str) -> None:
        text = ast.unparse(node).splitlines()[0] if not isinstance(node, ast.stmt) else ""
        shown = f" {text[:80]}" if text else f" {type(node).__name__}"
        self.out.append(f"<unreadable{shown} in {self.func.__qualname__}: {why}>")

    def catches(self, node: ast.AST, *errors: type[BaseException]) -> bool:
        """Whether a `try` around `node` catches every one of `errors`."""
        held = self.caught.get(id(node), [])
        return all(any(issubclass(error, kind) for kind in held) for error in errors)

    def read(self, func: Callable[..., Any], owner: type) -> None:
        # Its walk notes its own hints, the return hint too.
        self.out.extend(_raised_texts(func, owner, self.ctx))

    def dunders(self, names: tuple[str, ...], *operands: ast.expr | None) -> None:
        """The value could be any app class the read can see, so each one's version
        of these dunders is read once the read is done. A typed operand whose class
        gets one of them from a library or a builtin type hands itself to that code."""
        self.ctx.asked.update(("method", name, None) for name in names)
        for operand in operands:
            if operand is not None:
                self.syntax_hands(operand, names)

    def syntax_hands(self, operand: ast.expr, names: tuple[str, ...]) -> None:
        for kind in self.types_of(operand) or []:
            family = [kind, *_subclasses(kind)] if _owned(kind) else [kind]
            if any(_library_dunder(k, name) for k in family for name in names):
                self.received(operand, [operand])
                return

    def received(
        self,
        node: ast.AST,
        values: Iterable[ast.expr | None],
        objects: Iterable[object] = (),
    ) -> None:
        """Non-app code was handed these: it can call anything on an app object, so
        every app method in the closure of every app class among them is read."""
        seeds: set[type] = set()
        reasons: list[str] = []
        for value in values:
            if value is not None:
                seeds |= self.held(value, reasons)
        for obj in objects:
            seeds |= _object_classes(obj, reasons)
        for cls in _closure(seeds, reasons):
            for code, _ in _every_method(cls):
                self.read(code, cls)
        for reason in dict.fromkeys(reasons):
            self.refuse(node, reason)

    def held(
        self, node: ast.expr, reasons: list[str], following: frozenset[str] = frozenset()
    ) -> set[type]:
        """The app classes a value can be or hold at any depth, as far as it's typed."""
        # A splat's items are what the call gets: unpacking it iterates the value, and
        # a library's `__iter__` (a list's) hands the value on there.
        if isinstance(node, ast.NamedExpr):
            return self.held(node.value, reasons, following)
        parts: list[ast.expr] | None = None
        if isinstance(node, ast.Tuple | ast.List | ast.Set):
            parts = node.elts
        elif isinstance(node, ast.Dict):
            parts = [part for part in [*node.keys, *node.values] if part is not None]
        elif isinstance(node, ast.IfExp):
            parts = [node.body, node.orelse]
        elif isinstance(node, ast.BoolOp):
            parts = node.values
        if parts is not None:
            return set().union(*(self.held(part, reasons, following) for part in parts))
        if isinstance(node, ast.Name) and node.id in ("self", "cls"):
            return {self.owner} if _owned(self.owner) else set()
        values = self.statics(node)
        if values is not None:
            return set().union(*(_object_classes(value, reasons) for value in values))
        found: set[type] = set()
        if isinstance(node, ast.Name):
            for how in self.bindings.get(node.id, []):
                if isinstance(how, ast.arg):
                    found |= _hint_classes(self.hints.get(node.id))
                elif isinstance(how, ast.AnnAssign):
                    found |= _hint_classes(self.type_expression(how.annotation))
            value = self.assigned(node)
            if value is not None and node.id not in following:
                found |= self.held(value, reasons, following | {node.id})
        elif isinstance(node, ast.Call):
            found |= _hint_classes(self.call_hint(node))
        elif isinstance(node, ast.Attribute):
            for kind in self.types_of(node.value) or []:
                fields = getattr(kind, "model_fields", {})
                if node.attr in fields:
                    found |= _hint_classes(fields[node.attr].annotation)
                stored = inspect.getattr_static(kind, node.attr, None)
                if isinstance(stored, property) and stored.fget is not None:
                    found |= _hint_classes(_return_hint(stored.fget))
                for owner in kind.__mro__:
                    hints = annotationlib.get_annotations(
                        owner, format=annotationlib.Format.FORWARDREF
                    )
                    if node.attr in hints:
                        found |= _hint_classes(hints[node.attr])
        return found

    # Statements

    def body(self, statements: list[ast.stmt]) -> None:
        for statement in statements:
            self.statement(statement)

    def statement(self, node: ast.stmt) -> None:
        if isinstance(node, ast.Expr):
            self.expr(node.value)
        elif isinstance(node, ast.Return):
            if node.value is not None:
                self.expr(node.value)
        elif isinstance(node, ast.Pass | ast.Break | ast.Continue | ast.Import | ast.ImportFrom):
            pass  # imports were resolved up front
        elif isinstance(node, ast.If | ast.While):
            self.truth(node.test)
            self.body(node.body)
            self.body(node.orelse)
        elif isinstance(node, ast.For):
            self.expr(node.iter)
            self.dunders(_ITERATION, node.iter)
            self.bind(node.target, node.iter, node, each=True)
            self.body(node.body)
            self.body(node.orelse)
        elif isinstance(node, ast.Assign):
            self.expr(node.value)
            for target in node.targets:
                self.bind(target, node.value, node)
        elif isinstance(node, ast.AnnAssign):
            if node.value is not None:
                self.expr(node.value)
                self.bind(node.target, node.value, node)
        elif isinstance(node, ast.AugAssign):
            self.expr(node.value)
            if not isinstance(node.target, ast.Name):
                self.refuse(node.target, "an augmented assignment to anything but a name")
            self.operator(node.op, node.target, node.value, node)
        elif isinstance(node, ast.Raise):
            self.raised(node)
        elif isinstance(node, ast.Assert):
            self.truth(node.test)
            # An assert's message reaches the banner too ("Assertion failed, ...").
            if node.msg is None:
                self.out.append(f"<unreadable assert without a message: {ast.unparse(node.test)}>")
            else:
                self.expr(node.msg)
                self.out.extend(_message_texts(node.msg, self.scope, self.bindings))
        elif isinstance(node, ast.Try | ast.TryStar):
            self.body(node.body)
            for handler in node.handlers:
                self.body(handler.body)
            self.body(node.orelse)
            self.body(node.finalbody)
        elif isinstance(node, ast.Delete):
            for target in node.targets:
                if isinstance(target, ast.Subscript):
                    self.expr(target.value)
                    self.expr(target.slice)
                    self.dunders(("__delitem__",), target.value)
                    self.dunders(_KEYED, target.slice)
                elif isinstance(target, ast.Attribute):
                    self.expr(target.value)
                    self.dunders(("__delattr__",), target.value)
                    for kind, stored in self.having(target.value, target.attr):
                        self.data_descriptor(target, kind, stored, "__delete__")
                elif not isinstance(target, ast.Name):
                    self.refuse(target, "a del the sweep doesn't read")
        elif isinstance(node, ast.With):
            for item in node.items:
                self.expr(item.context_expr)
                if item.optional_vars is not None:
                    self.bind(item.optional_vars, None, node)
            self.dunders(("__enter__", "__exit__"), *(item.context_expr for item in node.items))
            self.body(node.body)
        else:
            self.out.append(
                f"<unreadable {type(node).__name__} statement in {self.func.__qualname__}>"
            )

    def raised(self, node: ast.Raise) -> None:
        if isinstance(node.exc, ast.Call):
            error = _exception_class(node.exc, self.scope, self.local)
            if error is None or _reaches_the_banner(error):
                self.out.extend(_call_texts(node.exc, self.scope, self.bindings))
            self.expr(node.exc, raised=True)
        else:
            exc = ast.unparse(node.exc) if node.exc is not None else "(re-raise)"
            self.out.append(f"<unreadable raise {exc}>")
        if node.cause is not None:
            self.expr(node.cause)

    def bind(
        self, target: ast.expr, value: ast.expr | None, how: ast.AST, each: bool = False
    ) -> None:
        """An assignment target: a name, an attribute, an item, or an unpacking."""
        if isinstance(target, ast.Name):
            return
        if isinstance(target, ast.Attribute):
            self.expr(target.value)
            if isinstance(target.value, ast.Name) and target.value.id in (
                "self",
                "cls",
            ):
                config = getattr(self.owner, "model_config", {})
                if isinstance(config, dict) and config.get("validate_assignment"):
                    self.refuse(target, "assigning to a field validates it, in pydantic's words")
            self.dunders(("__setattr__",), target.value)
            for kind, stored in self.having(target.value, target.attr):
                self.data_descriptor(target, kind, stored)
        elif isinstance(target, ast.Subscript):
            self.expr(target.value)
            self.expr(target.slice)
            self.dunders(("__setitem__",), target.value)
            self.dunders((*_KEYED, "__index__"), target.slice)
        elif isinstance(target, ast.Tuple | ast.List):
            self.dunders(_ITERATION, value)  # unpacking iterates the value
            starred = any(isinstance(item, ast.Starred) for item in target.elts)
            if not starred and not self.unpacks(value, len(target.elts), each):
                if not self.catches(how, ValueError):
                    self.refuse(target, "unpacking it can raise 'too many values to unpack'")
            for item in target.elts:
                self.bind(item, None, how)
        else:
            # A starred name (`a, *rest = value`) raises when there's too little to fill.
            self.refuse(target, "a starred unpacking can raise 'not enough values to unpack'")

    def data_descriptor(
        self, node: ast.AST, kind: type, stored: object, name: str = "__set__"
    ) -> None:
        """Assigning to (or deleting) an attribute that's an app data descriptor runs its
        `__set__` (or `__delete__`), looked up through its class's MRO, and a property
        runs its setter (or deleter). A library descriptor is handed the object."""
        if isinstance(stored, property):
            accessor = stored.fset if name == "__set__" else stored.fdel
            code = _own_code(accessor) if accessor is not None else None
            if code is not None:
                self.read(code, kind)
            elif accessor is not None:
                self.received(node, [], [kind])  # a library's setter or deleter
            return
        self.library_descriptor(node, kind, stored, name)
        definer = next((k for k in type(stored).__mro__ if name in vars(k)), None)
        if definer is None or not _owned(type(stored)):
            return
        code = _own_code(vars(definer)[name])
        if code is not None:
            self.read(code, type(stored))
        else:
            self.refuse(node, f"{definer.__name__}.{name} can't be read")

    def unpacks(self, value: ast.expr | None, size: int, each: bool) -> bool:
        """Whether `value` (or each item of it, in a loop) holds exactly `size` things."""
        if value is None:
            return False
        if not each:
            if isinstance(value, ast.Tuple | ast.List):
                return len(value.elts) == size and not any(
                    isinstance(item, ast.Starred) for item in value.elts
                )
            return _tuple_arity(self.call_hint(value)) == size
        if isinstance(value, ast.Call):
            func = value.func
            if isinstance(func, ast.Attribute) and func.attr == "items" and not value.args:
                # A dict's items are pairs; an untyped one is a dict's unless the app has `items`.
                # The app's own `items` would be read, but its arity can't be known.
                kinds = self.receiver_types(func.value)
                untyped = kinds is None and not any(
                    True for cls in self.ctx.candidates() for _ in _defined(cls, "items", "method")
                )
                return size == 2 and (kinds == [dict] or untyped)
            target = self.static(func)
            plain = not value.keywords and not any(isinstance(a, ast.Starred) for a in value.args)
            if target is builtins.enumerate and size == 2 and plain:
                return True
            if target is builtins.zip and plain and len(value.args) == size:
                return True
            return _item_arity(self.call_hint(value)) == size
        found = self.static(value)
        if isinstance(found, list | tuple | frozenset | set):
            return all(isinstance(item, tuple | list) and len(item) == size for item in found)
        return False

    # Expressions

    def truth(self, node: ast.expr) -> None:
        self.expr(node)
        self.dunders(_TRUTH, node)

    def expr(self, node: ast.expr | None, raised: bool = False) -> None:
        if isinstance(node, ast.Name):
            # A module-level value tells which app classes can turn up. A typed name's
            # class is noted with its hint, its value or the syntax around it.
            self.static(node)
            return
        if node is None or isinstance(node, ast.Constant):
            return
        if isinstance(node, ast.JoinedStr):
            for part in node.values:
                self.expr(part)
        elif isinstance(node, ast.FormattedValue):
            self.formatted(node)
        elif isinstance(node, ast.Tuple | ast.List | ast.Set):
            for item in node.elts:
                self.expr(item)
            if isinstance(node, ast.Set):
                self.dunders(_KEYED, *node.elts)
        elif isinstance(node, ast.Starred):
            self.expr(node.value)
            self.dunders(_ITERATION, node.value)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if key is None:
                    self.dunders(("keys", "__getitem__"), value)
                self.expr(key)
                self.expr(value)
            self.dunders(_KEYED, *node.keys)
        elif isinstance(node, ast.BoolOp):
            for value in node.values:
                self.truth(value)
        elif isinstance(node, ast.UnaryOp):
            self.expr(node.operand)
            self.dunders(_UNARY[type(node.op)], node.operand)
        elif isinstance(node, ast.BinOp):
            self.expr(node.left)
            self.expr(node.right)
            self.operator(node.op, node.left, node.right, node)
        elif isinstance(node, ast.Compare):
            self.expr(node.left)
            left = node.left
            for op, right in zip(node.ops, node.comparators, strict=True):
                self.expr(right)
                self.dunders(_COMPARED[type(op)], left, right)
                left = right
        elif isinstance(node, ast.IfExp):
            self.truth(node.test)
            self.expr(node.body)
            self.expr(node.orelse)
        elif isinstance(node, ast.Attribute):
            self.attribute(node)
        elif isinstance(node, ast.Subscript):
            self.expr(node.value)
            self.expr(node.slice)
            # The key is hashed (a mapping) or indexed (a sequence) on the way.
            self.dunders(("__getitem__", "__class_getitem__", "__missing__"), node.value)
            self.dunders((*_KEYED, "__index__"), node.slice)
        elif isinstance(node, ast.Slice):
            self.expr(node.lower)
            self.expr(node.upper)
            self.expr(node.step)  # its bounds are indexed by the subscript it sits in
        elif isinstance(node, ast.Call):
            self.call(node, raised)
        elif isinstance(node, ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp):
            for comp in node.generators:
                self.expr(comp.iter)
                self.dunders(_ITERATION, comp.iter)
                self.bind(comp.target, comp.iter, node, each=True)
                for condition in comp.ifs:
                    self.truth(condition)
            if isinstance(node, ast.DictComp):
                self.expr(node.key)
                self.expr(node.value)
            else:
                self.expr(node.elt)
            if isinstance(node, ast.SetComp):
                self.dunders(_HASH, node.elt)
            elif isinstance(node, ast.DictComp):
                self.dunders(_HASH, node.key)
        elif isinstance(node, ast.NamedExpr):
            self.expr(node.value)
        else:
            self.refuse(node, f"a {type(node).__name__} the sweep doesn't read")

    def formatted(self, node: ast.FormattedValue) -> None:
        self.expr(node.value)
        self.dunders(_TEXT, node.value)
        spec = node.format_spec
        if spec is None:
            return
        self.expr(spec)
        if self.catches(node, ValueError):
            return
        # A spec meant for another type raises ValueError ("Unknown format code"),
        # and a spec built at run time can be anything.
        if any(isinstance(part, ast.FormattedValue) for part in ast.walk(spec)):
            self.refuse(node.value, "a format spec built at run time can raise")
        elif not self.int_value(node.value):
            self.refuse(node.value, "a format spec can raise on a value of another type")

    def int_value(self, node: ast.expr) -> bool:
        """An int literal, or a local bound once by `ord()` or `len()`."""
        if isinstance(node, ast.Constant):
            return isinstance(node.value, int)
        value = self.assigned(node)
        return isinstance(value, ast.Call) and self.static(value.func) in _INT_BUILTINS

    def operator(self, op: ast.operator, left: ast.expr, right: ast.expr, node: ast.AST) -> None:
        name = _OPERATED[type(op)]
        self.dunders((f"__{name}__", f"__r{name}__", f"__i{name}__"), left, right)
        if isinstance(op, _PLAIN_OPERATORS):
            # Date arithmetic overflows at the calendar's ends, so a shift has to be
            # fixed. A date plus or minus something untyped could be a shift too.
            dated = self.timedelta_like(left) or self.timedelta_like(right)
            if isinstance(op, ast.Add | ast.Sub):
                dated = dated or self.dated_and_untyped(left, right)
            if dated and not (self.fixed(left) and self.fixed(right)):
                if not self.catches(node, OverflowError):
                    self.refuse(node, "date arithmetic can overflow on the date it's given")
            return
        if isinstance(op, ast.Mod):
            self.dunders(_TEXT, right)  # a str on the left formats what's on the right
        if isinstance(op, ast.Mod) and (
            isinstance(left, ast.JoinedStr)
            or (isinstance(left, ast.Constant) and isinstance(left.value, str))
        ):
            self.refuse(node, "% formatting can raise on what it's given")
            return
        divisor = right.value if isinstance(right, ast.Constant) else None
        safe = (
            isinstance(divisor, int | float)
            and not isinstance(divisor, bool)
            and divisor > 0
            and (not isinstance(op, ast.Pow) or divisor <= 4)
        )
        if not safe and not self.catches(node, ArithmeticError, ValueError):
            self.refuse(node, "this operator can raise on the value it's given")

    def timedelta_like(self, node: ast.expr, following: frozenset[str] = frozenset()) -> bool:
        """Whether a value is (or is built from) a timedelta: anything typed as one (a
        call to one, a module-level one, a parameter hinted as one), arithmetic on
        one, or a local assigned such arithmetic. A name that leads back to itself
        counts as one."""
        if isinstance(node, ast.BinOp):
            if self.dated(node.left) or self.dated(node.right):
                # A date less a date is a timedelta, a date plus or minus a timedelta
                # is a date, and an app date's own operator can hand back either:
                # whatever it is, what it feeds is date arithmetic.
                return True
            return self.timedelta_like(node.left, following) or self.timedelta_like(
                node.right, following
            )
        value = self.assigned(node)
        if value is not None and isinstance(node, ast.Name):
            if node.id in following:
                return True
            if self.timedelta_like(value, following | {node.id}):
                return True
        return timedelta in (self.receiver_types(node) or [])

    def dated_and_untyped(self, left: ast.expr, right: ast.expr) -> bool:
        """A date on one side and a value the sweep can't type on the other."""
        return (self.dated(left) and self.receiver_types(right) is None) or (
            self.dated(right) and self.receiver_types(left) is None
        )

    def dated(self, node: ast.expr) -> bool:
        """Whether a value is typed as a date or datetime."""
        return any(issubclass(kind, date) for kind in self.receiver_types(node) or [])

    def fixed(self, node: ast.expr) -> bool:
        """A literal, a module-level name, or a call given only those: not the request's."""
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.Name):
            return node.id not in self.local
        if isinstance(node, ast.Call):
            return self.fixed(node.func) and all(
                self.fixed(v) for v in [*node.args, *(kw.value for kw in node.keywords)]
            )
        if isinstance(node, ast.Attribute):
            return self.fixed(node.value)
        if isinstance(node, ast.BinOp):
            return self.fixed(node.left) and self.fixed(node.right)
        return False

    def attribute(self, node: ast.Attribute) -> None:
        """An attribute read: a property's getter runs, so the app's are read, and so
        does a class's own `__getattribute__`, whatever the attribute, and its
        `__getattr__` whenever the lookup raises AttributeError (a getter can)."""
        receiver = node.value
        self.expr(receiver)
        self.static(node)
        self.receiver_types(node)  # a typed value's class runs the syntax around it
        self.dunders(("__getattribute__",), receiver)
        self.dunders(("__getattr__",))
        self.falls_back(node, self.receiver_types(receiver) or [], node.attr)
        if isinstance(receiver, ast.Name) and receiver.id in ("self", "cls"):
            stored = inspect.getattr_static(self.owner, node.attr, _UNKNOWN)
            if stored is _UNKNOWN:
                if node.attr not in _instance_attributes(self.owner):
                    self.refuse(node, f"it isn't on {self.owner.__name__}")
                return
            self.read_attribute(node, self.owner, stored)
            self.ctx.asked.add(("property", node.attr, self.owner))
            return
        having = self.having(receiver, node.attr)
        if having:
            for kind, stored in having:
                self.read_attribute(node, kind, stored)
                self.ctx.asked.add(("property", node.attr, kind))
            return
        # An untyped receiver: it could be any app object with this property.
        self.ctx.asked.add(("property", node.attr, None))

    def read_attribute(self, node: ast.AST, kind: type, stored: object) -> None:
        """Read the code reading `stored` off a `kind` runs: an app getter or an
        app descriptor's `__get__`. A library descriptor the sweep doesn't know
        is refused."""
        found = _attribute_code(stored)
        if isinstance(found, str):
            self.refuse(node, found)
        elif found is not None:
            self.read(found, kind)
        self.library_descriptor(node, kind, stored, "__get__")

    def falls_back(self, node: ast.AST, kinds: list[type], attr: str) -> None:
        """The lookup falls back on `__getattr__` when it raises AttributeError: a getter
        can, and so can a name the class doesn't hold, but a field the object always
        holds or a plain class attribute can't. A library's `__getattr__` (pydantic's)
        is handed the object then."""
        for kind in kinds:
            if not _library_dunder(kind, "__getattr__"):
                continue
            fields = set(getattr(kind, "model_fields", {}))
            if dataclasses.is_dataclass(kind):
                fields.update(field.name for field in dataclasses.fields(kind))
            if attr in fields:
                continue
            stored = inspect.getattr_static(kind, attr, _UNKNOWN)
            plain = stored is not _UNKNOWN and not hasattr(type(stored), "__get__")
            if plain or isinstance(stored, _BINDS):
                continue
            self.received(node, [], [kind])

    def library_descriptor(self, node: ast.AST, kind: type, stored: object, name: str) -> None:
        """A descriptor a library wrote (an enum member's `value`, a cached property), or a
        property whose getter a library wrote (pydantic's `model_fields_set`), is handed
        the app object it's read off or set on."""
        if isinstance(stored, property) and name == "__get__":
            if stored.fget is not None and _own_code(stored.fget) is None:
                self.received(node, [], [kind])
            return
        if isinstance(stored, _LANGUAGE_DESCRIPTORS) or _owned(type(stored)):
            return
        if _library_dunder(type(stored), name):
            self.received(node, [], [kind])

    def possible_strings(self, node: ast.expr | None) -> set[str] | None:
        """Every str a name can hold, when it's a literal or a loop variable over a
        module-level table of literals (`for flag, link in FLAGGED_LINKS`)."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if not isinstance(node, ast.Name):
            return None
        found = self.static(node)
        if isinstance(found, str):
            return {found}  # a module-level name holding a str
        how = self.bindings.get(node.id, [])
        if len(how) != 1:
            return None
        loops = [n for n in ast.walk(self.tree) if isinstance(n, ast.For | ast.comprehension)]
        sources = [loop for loop in loops if any(t is how[0] for t in ast.walk(loop.target))]
        if len(sources) != 1:
            return None
        loop = sources[0]
        table = self.statics(loop.iter)
        found = self.static(loop.iter)
        items = (
            list(cast("Iterable[object]", found))
            if isinstance(found, list | tuple | frozenset | set)
            else None
        )
        if table is None or items is None:
            return None
        if loop.target is how[0]:
            picked: list[object] = items
        elif isinstance(loop.target, ast.Tuple):
            spot = next(i for i, t in enumerate(loop.target.elts) if t is how[0])
            picked = [
                item[spot] if isinstance(item, tuple | list) and len(item) > spot else None
                for item in items
            ]
        else:
            return None
        if all(isinstance(value, str) for value in picked):
            return {cast("str", value) for value in picked}
        return None

    def every_property(self, node: ast.AST, receiver: ast.expr) -> None:
        """`getattr(obj, name)` with a name built at run time: any property could run.
        A typed `obj` is handed to `getattr`, so `received` reads every method it and
        its subclasses have; an untyped one could be any candidate. (The `__getattr__`
        it can fall back on is asked by `getattr`'s builtin entry.)"""
        if self.receiver_types(receiver) is None:
            self.ctx.asked.add(("property", "*", None))

    # Calls

    def call(self, node: ast.Call, raised: bool) -> None:
        for arg in [*node.args, *(kw.value for kw in node.keywords)]:
            self.expr(arg)
        self.mentions(node)
        func = node.func
        if not isinstance(func, ast.Name | ast.Attribute):
            self.expr(func)  # a lambda, a subscript, another call's result
        if isinstance(func, ast.Name) and func.id == self.handler:
            return  # a wrap validator's inner schema, read as a field rule of its own
        if self.chained_super(node):
            return
        if isinstance(func, ast.Attribute):
            self.expr(func.value)
        self.static(func)
        if self.static(func) is builtins.getattr and node.args:
            name = node.args[1] if len(node.args) > 1 else None
            names = self.possible_strings(name)
            if names is None:
                self.every_property(node, node.args[0])
            for each in sorted(names or ()):
                self.attribute(ast.Attribute(value=node.args[0], attr=each, ctx=ast.Load()))
        # A try that catches ValueError keeps a library's words out, but app code
        # can still raise AssertionError: it's read anyway.
        guarded = self.catches(node, ValueError)
        reached = _called(node, self.scope, self.local, self.owner)
        if isinstance(reached, str):
            self.out.append(reached)
        elif reached is not None:
            self.invoke(node, reached.obj, node, guarded, reached.owner, reached.read_off)
        else:
            self.foreign(node, guarded)
        # An exception built anywhere can be raised later (an error factory).
        error = _exception_class(node, self.scope, self.local)
        if error is not None and _reaches_the_banner(error):
            if not raised:
                self.out.extend(_call_texts(node, self.scope, self.bindings))
            self.out.extend(_init_texts(error, self.ctx))

    def mentions(self, call: ast.Call) -> None:
        """Every app callable mentioned anywhere in a call is read, whatever the spelling:
        an argument at any depth (a splat, a conditional, a walrus, a container), the
        table a method reads (`_TABLE.get(...)`), a local followed to its assignments.
        A library callable handed on is judged through the call; what a call returns
        is B3 (the callee itself is read where it's called)."""
        roots: list[ast.expr] = [*call.args, *(kw.value for kw in call.keywords)]
        func = call.func
        if isinstance(func, ast.Attribute):
            roots.append(func.value)
        elif not isinstance(func, ast.Name | ast.Call):
            roots.append(func)  # a conditional, a walrus or a subscript callee
        for root in roots:
            for node in _mention_walk(root):
                for target in self.mentioned(node, frozenset()):
                    self.invoke_all(node, target.obj, target.owner)

    def mentioned(
        self, node: ast.Name | ast.Attribute | ast.Call, following: frozenset[str]
    ) -> list[_Target]:
        """What a name, an attribute chain or a call can be. A local is followed to
        what binds it; a name that resolves to nothing is refused; a call's result is
        B3, except an app object built right there (`Key()`)."""
        if isinstance(node, ast.Call):
            built = self.static(node.func)
            if isinstance(built, type) and _owned(built):
                return [_Target(_Built(built), built)]
            return []
        if isinstance(node, ast.Name):
            if node.id in ("self", "cls") or node.id == self.handler:
                return []
            if node.id in self.local:
                if node.id in following:
                    return []
                values, _ = self.followed(node.id)
                return [
                    target
                    for value in values
                    for each in _mention_walk(value)
                    for target in self.mentioned(each, following | {node.id})
                ]
            found = self.static(node)
            if found is _UNKNOWN:
                self.refuse(node, f"it names {node.id}, which isn't a module name")
                return []
            return [_Target(found)]
        root: ast.expr = node
        while isinstance(root, ast.Attribute):
            root = root.value
        if isinstance(root, ast.Name) and root.id in self.local and root.id not in ("self", "cls"):
            # A method of a local value: its class's, or any candidate's if it's untyped.
            kinds = self.receiver_types(node.value) or []
            if kinds and all(node.attr in getattr(k, "model_fields", {}) for k in kinds):
                return []  # a field's value: JSON can't hold a callable
            having = self.having(node.value, node.attr)
            if not having:
                self.ctx.asked.add(("method", node.attr, None))
            return [_Target(stored, kind) for kind, stored in having]
        targets = self.callees(node)
        if not targets:
            container = self.static(node.value)
            if isinstance(container, ModuleType | type) and _owned(container):
                self.refuse(node, f"it names {ast.unparse(node)}, which isn't there")
        return targets

    def invoke_all(self, node: ast.AST, found: object, owner: type | None = None) -> None:
        """`invoke` on what's mentioned, and on everything a table holds: a mapping's keys
        and values, a collection's items, at any depth (each once, by id). An iterator
        can't be looked into without using it up, so it's refused."""
        todo: list[object] = [found]
        seen: set[int] = set()
        while todo:
            value = todo.pop()
            if id(value) in seen:
                continue
            seen.add(id(value))
            if isinstance(value, collections.abc.Iterator) and not callable(value):
                self.refuse(node, _unreadable_iterator(value))
            elif isinstance(value, collections.abc.Mapping):
                mapping = cast("collections.abc.Mapping[object, object]", value)
                todo.extend([*mapping.keys(), *mapping.values()])
            elif isinstance(value, collections.abc.Collection) and not isinstance(value, _FLAT):
                todo.extend(cast("collections.abc.Collection[object]", value))
            else:
                self.invoke(
                    node, value, None, guarded=False, owner=owner if value is found else None
                )

    def followed(self, name: str) -> tuple[list[ast.expr], set[str]]:
        """What can bind a local: the value of every assignment (an unpacked one's own
        item), a loop's or comprehension's iterable, a walrus; and how else it's
        bound ("param", "result" for a `with`, "other")."""
        values: list[ast.expr] = []
        other: set[str] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.arg) and node.arg == name:
                other.add("param")
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    values.extend(_assigned_parts(target, node.value, name))
            elif isinstance(node, ast.AnnAssign | ast.AugAssign | ast.NamedExpr):
                if isinstance(node.target, ast.Name) and node.target.id == name and node.value:
                    values.append(node.value)
            elif isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
                if any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(node.target)):
                    values.append(node.iter)
            elif isinstance(node, ast.withitem) and node.optional_vars is not None:
                if any(
                    isinstance(n, ast.Name) and n.id == name for n in ast.walk(node.optional_vars)
                ):
                    other.add("result")
            elif isinstance(node, ast.ExceptHandler) and node.name == name:
                other.add("other")
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                if node is not self.tree and node.name == name:
                    other.add("other")
        return values, other

    def call_local(self, node: ast.Call, guarded: bool) -> None:
        """A local called: followed like one handed on, so both read it the same way.
        One that holds a call's result is B3, judged like any computed callable; one
        bound some other way (a parameter, an `except`, a nested def) is refused."""
        name = cast("ast.Name", node.func).id
        values, other = self.followed(name)
        targets = [
            target
            for value in values
            for each in _mention_walk(value)
            for target in self.mentioned(each, frozenset({name}))
        ]
        for target in targets:
            self.invoke(node, target.obj, node, guarded, target.owner)
        if other - {"result"} or not (targets or values):
            self.refuse(node, f"it calls the local name {name}")
        elif not targets or "result" in other:
            if not guarded:
                self.judge(f"<call on {name}>", node, fixed_ok=False)

    def callees(self, node: ast.expr) -> list[_Target]:
        """Everything `node` can be when it's called or handed on to be called: a
        module-level name or chain, every entry of a module-level table, `self.x` /
        `cls.x`, an attribute of a module-level object or class, or an app object
        built right there (`Key()`). The attribute read itself is walked as one."""
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
                stored = inspect.getattr_static(self.owner, node.attr, _UNKNOWN)
                return [] if stored is _UNKNOWN else [_Target(stored, self.owner)]
            # A module-level object or class, or every entry of a table it's read from.
            found: list[_Target] = []
            for container in self.statics(node.value) or []:
                if isinstance(container, ModuleType):
                    continue
                stored = inspect.getattr_static(container, node.attr, _UNKNOWN)
                kind = container if isinstance(container, type) else type(container)
                if stored is not _UNKNOWN:
                    found.append(_Target(stored, kind))
            if found or not isinstance(self.static(node.value), ModuleType):
                return found
        if isinstance(node, ast.Call):
            built = self.static(node.func)
            return (
                [_Target(_Built(built), built)] if isinstance(built, type) and _owned(built) else []
            )
        return [_Target(value) for value in self.statics(node) or []]

    def invoke(
        self,
        node: ast.AST,
        target: object,
        call: ast.Call | None,
        guarded: bool,
        owner: type | None = None,
        read_off: object = None,
    ) -> None:
        """What calling `target` runs, read the same way on every path.

        `call` is the call when it happens right here, so library code is judged
        with its arguments; None when it's handed on (or bound into a partial), and
        the call it's handed to is judged instead. `owner` is the class `self` or
        `cls` means in the code; `read_off` is the object or class it was read off,
        when that read runs a descriptor first.
        """
        if read_off is not None and not self.plain_read(node, target, owner, read_off):
            return
        if isinstance(target, _Built):
            self.read_called(node, target.kind)
            return
        if isinstance(target, classmethod | staticmethod):
            target = target.__func__  # as stored on the class, before it binds
        if not callable(target):
            return  # data handed to a call, not something it calls
        via_partial = False
        bound_objects: list[object] = []
        partial_values: list[object] = []
        while True:
            if inspect.ismethod(target):
                bound = target.__self__
                bound_objects.append(bound)
                self.ctx.note(bound)
                owner = bound if isinstance(bound, type) else type(bound)
                target = target.__func__
            elif isinstance(target, functools.partial):
                # A partial runs what it wraps with what it was built with, unless
                # an app subclass calls something of its own.
                definer = next(k for k in type(target).__mro__ if "__call__" in vars(k))
                if definer is not functools.partial:
                    self.read_called(node, type(target))
                self.read_bound(node, target)
                partial_values.extend([*target.args, *target.keywords.values()])
                if call is not None:
                    call = _with_bound(target, call)
                target = target.func
                via_partial = True
            else:
                break
        if partial_values:
            # `functools.partial` itself is handed what it binds, whatever it calls.
            self.received(node, [], partial_values)
        if read_off is not None and _own_code(target) is None and callable(target):
            # A method a decorator or library wrote onto an app class is handed the object.
            bound_objects.append(owner if read_off is _AN_INSTANCE else read_off)
        code = _own_code(target)
        if code is not None:
            self.read(code, owner or self.owner)
        elif isinstance(target, type):
            self.construct(node, target, call, guarded, via_partial)
        elif _owned(type(target)):
            # An app object called like a function runs its class's __call__.
            self.read_called(node, type(target))
        elif _qualified(target) == _MODEL_DUMP and owner is not None and _serializes(owner):
            # App code runs in the dump, so a ValueError `try` doesn't cover it.
            self.refuse(node, f"{owner.__name__} has a serializer of its own")
        else:
            name = _qualified(target)
            if call is not None and not guarded:
                self.judge(name, call, fixed_ok=True)
            self.builtin(name)
            # A builtin method's object (a builtin function's is a module: no class).
            receiver = getattr(target, "__self__", None)
            if receiver is not None:
                bound_objects.append(receiver)
            self.received(node, _arguments(call), bound_objects)

    def builtin(self, name: str) -> None:
        """A builtin asks the dunders it calls on what it's handed (`_builtin_dunders`)
        of every candidate: an untyped value has no closure for `received` to read."""
        if name.startswith("builtins."):
            self.dunders(_builtin_dunders(name) or ())

    def plain_read(
        self, node: ast.AST, stored: object, owner: type | None, read_off: object
    ) -> bool:
        """Whether reading `stored` off a class or object hands back what's stored (or a
        plain binding of it). An app descriptor's `__get__` is read, and the call of
        whatever it hands back is refused; a library descriptor is refused."""
        if isinstance(read_off, type) and isinstance(stored, property | functools.cached_property):
            return True  # read off the class, a property is just itself
        found = _attribute_code(stored)
        if found is None:
            return True
        if isinstance(found, str):
            self.refuse(node, found)
        else:
            self.read(found, owner or self.owner)
            self.refuse(node, "it calls what an attribute read hands back")
        return False

    def construct(
        self, node: ast.AST, built: type, call: ast.Call | None, guarded: bool, via_partial: bool
    ) -> None:
        """What building `built` runs: an app class's constructor, an app enum's or
        model's validation (library words), a library class's own."""
        if issubclass(built, BaseException):
            # A bare exception class called here is read by `call`; through a partial
            # (or handed on) its message and `__init__` are read here.
            if _reaches_the_banner(built) and (via_partial or call is None):
                if call is not None:
                    self.out.extend(_call_texts(call, self.scope, self.bindings))
                self.out.extend(_init_texts(built, self.ctx))
            if not _owned(built) or _library_dunder(built, "__init__"):
                self.received(node, _arguments(call), [built] if _owned(built) else [])
            return
        for factory in _default_factories(built):
            self.invoke(node, factory, None, guarded=False)
        library_words = issubclass(built, enum.Enum | BaseModel) or is_pydantic_dataclass(built)
        if _owned(built) and not library_words:
            self.out.extend(_constructor_texts(built, self.ctx))
            return
        name = _qualified(built)
        if call is not None and not guarded:
            self.judge(name, call, fixed_ok=True)
        if not _owned(built):
            self.builtin(name)
        # Library code builds it (pydantic or enum builds an app model or enum), handed
        # what the call gives it and, for an app class, the new object.
        self.received(node, _arguments(call), [built] if _owned(built) else [])

    def read_called(self, node: ast.AST, kind: type) -> None:
        """An app object called like a function runs its class's `__call__`, with the
        object's own class as `self` (a subclass can override what it calls)."""
        klass = next((k for k in kind.__mro__ if "__call__" in vars(k)), None)
        if klass is None:
            return  # not callable at all: calling it is a TypeError
        code = _own_code(vars(klass)["__call__"])
        if code is not None:
            self.read(code, kind)
        else:
            self.refuse(node, f"{klass.__name__}.__call__ can't be read")

    def read_bound(self, node: ast.AST, partial: functools.partial[Any]) -> None:
        """What's bound into a partial is handed on to what it wraps: app code is read.
        (The partial itself is handed each value, so `received` reads every method of
        its class, the dunders it meets among them.)"""
        for value in [*partial.args, *partial.keywords.values()]:
            self.invoke(node, value, None, guarded=False)

    def chained_super(self, node: ast.Call) -> bool:
        """`super().__init__(...)` (or `Base.__init__(self, ...)`) inside that same
        method: the constructor readers read every app class up the chain."""
        func = node.func
        name = self.func.__name__
        if not isinstance(func, ast.Attribute) or func.attr != name:
            return False
        if name not in ("__init__", "__new__", "__post_init__"):
            return False
        base = func.value
        if isinstance(base, ast.Call) and ast.unparse(base.func) == "super" and not base.args:
            return True
        return isinstance(self.static(base), type)

    def foreign(self, node: ast.Call, guarded: bool) -> None:
        """A call `_called` can't pin down: a method on a value, or a call on a
        computed callable (an app object built in place, a table entry), or a
        library call that has to be on `_QUIET_CALLS` (not judged under a `try`
        that catches ValueError)."""
        func = node.func
        if isinstance(func, ast.Name) and func.id in self.local:
            self.call_local(node, guarded)
            return
        if isinstance(func, ast.Attribute):
            receiver = func.value
            static = self.static(receiver)
            if static is _UNKNOWN or not isinstance(static, ModuleType | type):
                self.method(node, func, receiver, guarded)
                return
        targets = self.callees(func)
        for target in targets:
            self.invoke(node, target.obj, node, guarded, target.owner)
        if targets:
            return
        name = _foreign_call(node, self.scope, self.local)
        if not guarded:
            self.judge(name, node, fixed_ok=True)
        if name is not None:
            self.dunders(_BUILTIN_DUNDERS.get(name, ()))

    def method(
        self, node: ast.Call, func: ast.Attribute, receiver: ast.expr, guarded: bool
    ) -> None:
        """A method on a value: read the app's, judge a library's."""
        having = self.having(receiver, func.attr)
        static = self.static(receiver)
        held = vars(static).get(func.attr, _UNKNOWN) if hasattr(static, "__dict__") else _UNKNOWN
        if held is not _UNKNOWN and static is not _UNKNOWN:
            # A module-level object's own attribute: nothing binds it to the object.
            self.invoke(node, held, node, guarded)
            return
        self.dunders(("__getattribute__",), receiver)
        self.dunders(("__getattr__",))
        self.falls_back(node, self.receiver_types(receiver) or [], func.attr)
        if not having:
            # It could be any app object with this method, or a library one; what a
            # builtin of that name would call on what it's handed is asked too.
            self.ctx.asked.add(("method", func.attr, None))
            self.dunders(_DOTTED_DUNDERS.get(f".{func.attr}", ()))
            self.received(node, _arguments(node))  # whatever it is, it may be a library's
            if not guarded:
                self.judge(_foreign_call(node, self.scope, self.local), node, fixed_ok=False)
            return
        # A module-level value isn't the request's, so literals keep its call fixed.
        fixed = self.statics(receiver) is not None and _fixed_arguments(node)
        for kind, stored in having:
            self.ctx.asked.add(("method", func.attr, kind))
            if isinstance(stored, _PLAIN_METHODS):
                code = _own_code(stored)
                if code is not None:
                    self.read(code, kind)
                    continue
            elif _resolvable(stored):
                # Anything else the resolver knows (an app object, a partial, a class,
                # a bound method, a descriptor) is read the way any call reads it.
                self.invoke(node, stored, node, guarded, kind, _AN_INSTANCE)
                continue
            definer = next(k for k in kind.__mro__ if func.attr in vars(k))
            qualified = f"{definer.__module__}.{definer.__qualname__}.{func.attr}"
            if qualified == _MODEL_DUMP and _serializes(kind):
                # App code runs in the dump, so a ValueError `try` doesn't cover it.
                self.refuse(node, f"{kind.__name__} has a serializer of its own")
                continue
            if not _owned(definer) or (callable(stored) and _own_code(stored) is None):
                # A library's method, or one a decorator wrote onto an app class.
                self.builtin(qualified)
                self.received(node, [receiver, *_arguments(node)])
            if fixed or guarded:
                continue
            if qualified not in _QUIET_CALLS:
                qualified = f".{func.attr}"
            self.judge(qualified, node, fixed_ok=False)

    def having(self, receiver: ast.expr, attr: str) -> list[tuple[type, object]]:
        """The classes the receiver can be that have `attr`, with what they hold.

        A class without it is dropped: code that narrowed the value (an
        `isinstance` check) never reaches it there, and if none has it the value
        counts as untyped.
        """
        out: list[tuple[type, object]] = []
        for kind in self.receiver_types(receiver) or []:
            stored = inspect.getattr_static(kind, attr, _UNKNOWN)
            if stored is not _UNKNOWN:
                out.append((kind, stored))
        return out

    def judge(self, name: str | None, node: ast.Call, fixed_ok: bool) -> None:
        if name is None:
            return
        # Literals only count for a resolved name: a method's receiver, or a computed
        # callable, can be the input itself.
        fixed = fixed_ok and not name.startswith((".", "<")) and _fixed_arguments(node)
        if not fixed and not _quiet(name, node, self.tree, self.scope):
            self.out.append(f"<unreadable call {name}: it can raise its own message>")

    # What the sweep can tell about a value without running anything

    def assigned(self, node: ast.expr) -> ast.expr | None:
        """The value of the one plain assignment that binds a local name."""
        if not isinstance(node, ast.Name):
            return None
        how = self.bindings.get(node.id, [])
        if len(how) == 1 and isinstance(how[0], ast.Assign | ast.AnnAssign):
            return how[0].value
        return None

    def static(self, node: ast.expr | None) -> object:
        """What a module-level name, attribute chain or table lookup holds, or _UNKNOWN."""
        found = self.lookup(node)
        if found is not _UNKNOWN:
            self.ctx.note(found)
        return found

    def lookup(self, node: ast.expr | None) -> object:
        if isinstance(node, ast.Name):
            if node.id in self.local:
                return _UNKNOWN
            if node.id in self.scope:
                return self.scope[node.id]
            return getattr(builtins, node.id, _UNKNOWN)
        if isinstance(node, ast.Attribute):
            owner = self.static(node.value)
            if owner is _UNKNOWN:
                return _UNKNOWN
            if isinstance(owner, ModuleType):
                return getattr(owner, node.attr, _UNKNOWN)
            return _safe_get(owner, node.attr)
        return _UNKNOWN

    def statics(self, node: ast.expr) -> list[object] | None:
        """Every value an expression can hold, when it reads module-level data only."""
        found = self.static(node)
        if found is not _UNKNOWN:
            return [found]
        if isinstance(node, ast.Subscript):
            tables = self.statics(node.value)
            if tables is None:
                return None
            out: list[object] = []
            for table in tables:
                if isinstance(table, dict):
                    out.extend(cast("dict[object, object]", table).values())
                elif isinstance(table, list | tuple):
                    out.extend(cast("list[object]", table))
                else:
                    return None
            return out
        return None

    def call_hint(self, node: ast.expr | None, following: frozenset[str] = frozenset()) -> object:
        """The return hint of the app function a call reaches, when it can be found."""
        if not isinstance(node, ast.Call):
            return None
        func = node.func
        if self.static(func) is typing.cast and node.args:
            return self.type_expression(node.args[0])
        target = self.static(func)
        if target is _UNKNOWN and isinstance(func, ast.Attribute):
            kinds = self.receiver_types(func.value, following)
            hints = {
                repr(_return_hint(inspect.getattr_static(kind, func.attr, None)))
                for kind in kinds or []
            }
            if kinds and len(hints) == 1:
                return _return_hint(inspect.getattr_static(kinds[0], func.attr, None))
            return None
        if isinstance(target, type):
            return target
        return _return_hint(getattr(target, "__func__", target)) if callable(target) else None

    def type_expression(self, node: ast.expr) -> object:
        """A type written in code (`dict[str, str]`), built from module-level names only."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return None
        allowed = (ast.Name, ast.Attribute, ast.Subscript, ast.Tuple, ast.BinOp, ast.BitOr)
        for part in ast.walk(node):
            if not isinstance(part, (*allowed, ast.Load, ast.Constant)):
                return None
            if isinstance(part, ast.Name) and self.static(part) is _UNKNOWN:
                return None
        names = {**vars(builtins), **self.scope}
        try:
            return eval(compile(ast.Expression(node), "<hint>", "eval"), names)  # noqa: S307
        except Exception:  # a hint it can't build is just unknown
            return None

    def receiver_types(
        self, node: ast.expr, following: frozenset[str] = frozenset()
    ) -> list[type] | None:
        """The classes a value can be, or None when the sweep can't tell. Each one is
        noted, so the dunders syntax runs on it are read through its MRO."""
        kinds = self.types_of(node, following)
        for kind in kinds or []:
            self.ctx.note(kind)
        return kinds

    def types_of(
        self, node: ast.expr, following: frozenset[str] = frozenset()
    ) -> list[type] | None:
        """`receiver_types` without noting. A name that leads back to itself is untyped."""
        if isinstance(node, ast.Name) and node.id in ("self", "cls"):
            return [self.owner] if node.id == "self" else None
        values = self.statics(node)
        if values is not None:
            kinds = list(dict.fromkeys(type(v) for v in values))
            return kinds or None
        if isinstance(node, ast.Name):
            how = self.bindings.get(node.id, [])
            if len(how) == 1 and isinstance(how[0], ast.arg):
                return _hint_types(self.hints.get(node.id))
            value = self.assigned(node)
            if value is None or node.id in following:
                return None
            return self.receiver_types(value, following | {node.id})
        if isinstance(node, ast.Dict | ast.DictComp):
            return [dict]
        if isinstance(node, ast.List | ast.ListComp):
            return [list]
        if isinstance(node, ast.Set | ast.SetComp):
            return [set]
        if isinstance(node, ast.JoinedStr):
            return [str]
        if isinstance(node, ast.Constant):
            return [type(node.value)]
        if isinstance(node, ast.Call):
            return _hint_types(self.call_hint(node, following))
        if isinstance(node, ast.Attribute):
            kinds = self.receiver_types(node.value, following)
            if kinds is None or len(kinds) != 1:
                return None
            fields = getattr(kinds[0], "model_fields", {})
            if node.attr in fields:
                # A pydantic field holds what its annotation says.
                return _hint_types(fields[node.attr].annotation)
            stored = inspect.getattr_static(kinds[0], node.attr, None)
            getter = stored.fget if isinstance(stored, property) else None
            return _hint_types(_return_hint(getter)) if getter is not None else None
        return None


def _default_factories(built: type) -> list[Callable[..., object]]:
    """The default factories building an app class runs: a dataclass's, a pydantic
    model's or a pydantic dataclass's fields' `default_factory`."""
    if not _owned(built):
        return []
    found: list[object] = []
    if dataclasses.is_dataclass(built):
        found.extend(f.default_factory for f in dataclasses.fields(built))
    for fields in (getattr(built, "model_fields", {}), getattr(built, "__pydantic_fields__", {})):
        found.extend(field.default_factory for field in cast("dict[str, Any]", fields).values())
    return [factory for factory in dict.fromkeys(found) if callable(factory)]


def _constructor_texts(built: type, ctx: _Context) -> Iterator[str]:
    """What building an app class can raise.

    Reads every app `__init__` and `__new__` up the class's chain, a metaclass's
    `__call__`, and a dataclass's `__post_init__` when `dataclasses` wrote its
    `__init__` (with `init=False` its own `__init__` is read instead). One that
    comes from a library base (`class Table(dict)`) can raise in that library's
    words, so it's refused.
    """
    meta = type(built)
    definer = next(k for k in inspect.getmro(meta) if "__call__" in vars(k))
    meta_call = vars(definer)["__call__"]
    if meta_call is not type.__call__:
        # Looked up through the metaclass's MRO, as Python does. `type.__call__` just
        # builds the instance, which the rest of this reads; any other __call__ that
        # isn't app code can't be read.
        code = _own_code(meta_call)
        if code is not None:
            yield from _raised_texts(code, meta, ctx)
        else:
            yield f"<unreadable {meta.__name__}.__call__>"
    for name in ("__new__", "__init__"):
        for owner in built.__mro__:
            if name not in vars(owner) or owner is object:
                continue
            stored = vars(owner)[name]
            func = getattr(stored, "__func__", stored)
            if dataclasses.is_dataclass(owner) and _generated(owner, name, func):
                for post in built.__mro__:
                    if "__post_init__" in vars(post):
                        yield from _method_texts(post, "__post_init__", built, ctx)
                break  # a generated __init__ never calls up the chain
            if not _owned(owner):
                yield f"<unreadable {built.__name__}: its {name} comes from {owner.__name__}>"
                break
            yield from _method_texts(owner, name, built, ctx)


def _method_texts(owner: type, name: str, built: type, ctx: _Context) -> Iterator[str]:
    code = _own_code(getattr(vars(owner)[name], "__func__", vars(owner)[name]))
    if code is None:
        yield f"<unreadable {owner.__name__}.{name}>"
    else:
        yield from _raised_texts(code, built, ctx)


#: Calls the sweep doesn't read through that can't put their own words in a 422:
#: none of them raises ValueError on a value the request sends. A name that starts
#: with a dot is a method on a value the sweep can't type, so it's allowed on any.
_QUIET_CALLS: dict[str, str] = {
    "builtins.all": "TypeError at worst",
    "builtins.any": "TypeError at worst",
    "builtins.bool": "calls __bool__; nothing here has one that raises",
    "builtins.dict.fromkeys": "TypeError at worst",
    "builtins.dict.get": "never raises on a hashable key",
    "functools.partial": "builds a partial and runs nothing; what it wraps is read or judged "
    "where it's called or handed on",
    "builtins.enumerate": "TypeError at worst",
    "builtins.zip": "TypeError at worst; with strict=True it raises ValueError, so that's refused",
    "pydantic.main.BaseModel.model_dump": "the model's own validated fields; a model with a "
    "serializer of its own is refused at the call",
    "builtins.frozenset": "TypeError at worst",
    "builtins.getattr": "AttributeError, not ValueError",
    "builtins.isinstance": "TypeError at worst",
    "builtins.iter": "TypeError at worst with one argument; with two it calls the first",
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
    "re.Pattern.sub": "re.error, and only for a bad pattern; a replacement it calls has to be read",
    "re.fullmatch": "re.error, and only for a bad pattern",
    "re.prefixmatch": "re.error, and only for a bad pattern",
    "re.search": "re.error, and only for a bad pattern",
    "re.sub": "re.error, and only for a bad pattern; a replacement it calls has to be read",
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
    ".replace": "a string's replace(old, new) or a datetime's replace(tzinfo=...) only: a "
    "date's replace(year=...) can raise",
    ".setdefault": "a dict's",
    ".split": "a string's",
    ".strip": "a string's",
    ".to_integral_value": "a Decimal's: InvalidOperation is an ArithmeticError",
    ".upper": "a string's",
    ".values": "a dict's",
}


def _one_argument(node: ast.Call, _tree: ast.AST, _scope: dict[str, object]) -> bool:
    # `str(*value)` is one argument in the source and any number at run time.
    starred = any(isinstance(arg, ast.Starred) for arg in node.args)
    return len(node.args) <= 1 and not node.keywords and not starred


def _replace_shape(node: ast.Call, _tree: ast.AST, _scope: dict[str, object]) -> bool:
    if node.keywords:
        return not node.args and [kw.arg for kw in node.keywords] == ["tzinfo"]
    # Two strings: a date's replace(2029, 2) takes two numbers, and a string on a
    # date is a TypeError, not words in a 422.
    return len(node.args) == 2 and all(
        isinstance(arg, ast.Constant) and isinstance(arg.value, str) for arg in node.args
    )


def _split_shape(node: ast.Call, _tree: ast.AST, _scope: dict[str, object]) -> bool:
    """`.split()`, `.split(" ")` or `.split(" ", n)`: a separator that isn't a
    non-empty literal can be empty, and that's a ValueError ("empty separator").
    A maxsplit can only be a TypeError."""
    if node.keywords or len(node.args) > 2:
        return False
    if not node.args:
        return True
    sep = node.args[0]
    return isinstance(sep, ast.Constant) and (sep.value is None or sep.value not in ("", b""))


def _not_strict(node: ast.Call, _tree: ast.AST, _scope: dict[str, object]) -> bool:
    """`zip(a, b)` without strict: strict=True raises ValueError on uneven input."""
    return not node.keywords and not any(isinstance(arg, ast.Starred) for arg in node.args)


def _literal_form(node: ast.Call, _tree: ast.AST, _scope: dict[str, object]) -> bool:
    return bool(node.args) and isinstance(node.args[0], ast.Constant)


def _module_path_handle(node: ast.Call, tree: ast.AST, scope: dict[str, object]) -> bool:
    """`json.load(handle)` inside `with SOME_PATH.open(...) as handle`, where SOME_PATH
    is a module-level Path and `handle` is bound only there: the app's own data
    file, not one built from the request. (A local Path's `.open()` is refused
    as a call on its own, so a local shadowing SOME_PATH never gets this far.)"""
    if len(node.args) != 1 or node.keywords or not isinstance(node.args[0], ast.Name):
        return False
    handle = node.args[0].id
    stores = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Name) and n.id == handle and not isinstance(n.ctx, ast.Load)
    ]
    if len(stores) != 1:
        return False
    for statement in ast.walk(tree):
        if not isinstance(statement, ast.With):
            continue
        inside = any(n is node for part in statement.body for n in ast.walk(part))
        for item in statement.items:
            opened = item.context_expr
            if (
                inside
                and item.optional_vars is stores[0]
                and isinstance(opened, ast.Call)
                and isinstance(opened.func, ast.Attribute)
                and opened.func.attr == "open"
                and isinstance(opened.func.value, ast.Name)
                and isinstance(scope.get(opened.func.value.id), PurePath)
            ):
                return True
    return False


def _read_replacement(node: ast.Call, tree: ast.AST, scope: dict[str, object], at: int) -> bool:
    """A `sub` calls a replacement that isn't a string: it has to be a literal, or
    app code the walker reads where it's handed on, not a library callable."""
    repl = next((kw.value for kw in node.keywords if kw.arg == "repl"), None)
    if repl is None and len(node.args) > at:
        repl = node.args[at]
    if isinstance(repl, ast.JoinedStr):
        return True
    if isinstance(repl, ast.Constant):
        return isinstance(repl.value, str | bytes)
    if not isinstance(repl, ast.Name) or repl.id in _local_names(tree) or repl.id not in scope:
        return False
    found = scope[repl.id]
    if isinstance(found, str | bytes) or _own_code(found) is not None:
        return True
    return _owned(type(found)) and callable(found) and not isinstance(found, type)


def _sub_shape(node: ast.Call, tree: ast.AST, scope: dict[str, object]) -> bool:
    return _read_replacement(node, tree, scope, 1)  # re.sub(pattern, repl, string)


def _pattern_sub_shape(node: ast.Call, tree: ast.AST, scope: dict[str, object]) -> bool:
    return _read_replacement(node, tree, scope, 0)  # pattern.sub(repl, string)


#: The entries that only hold in some shapes, checked at the call.
_QUIET_WHEN: dict[str, Callable[[ast.Call, ast.AST, dict[str, object]], bool]] = {
    "builtins.str": _one_argument,
    # iter(f, sentinel) calls f, which a library one can raise in.
    "builtins.iter": _one_argument,
    "re.sub": _sub_shape,
    "re.Pattern.sub": _pattern_sub_shape,
    ".replace": _replace_shape,
    ".split": _split_shape,
    "builtins.zip": _not_strict,
    "unicodedata.normalize": _literal_form,
    "json.load": _module_path_handle,
}


def _bound_value(value: object) -> ast.expr:
    """A partial's bound argument as source: a literal as itself, anything else as
    a name, which no quiet shape takes for a literal."""
    if value is None or isinstance(value, str | bytes | int | float | bool):
        return ast.Constant(value)
    return ast.Name(id="_bound", ctx=ast.Load())


def _mention_walk(node: ast.expr) -> Iterator[ast.Name | ast.Attribute | ast.Call]:
    """The names and attribute chains an expression mentions, at any depth, but not
    inside a call (read where it is) or a lambda (refused). A call comes out as
    itself: what it returns is B3, unless it builds an app object right there."""
    todo: list[ast.AST] = [node]
    while todo:
        each = todo.pop()
        if isinstance(each, ast.Call):
            yield each
            continue
        if isinstance(each, ast.Lambda):
            continue
        if isinstance(each, ast.Name | ast.Attribute) and isinstance(each.ctx, ast.Load):
            yield each
            if isinstance(each, ast.Attribute) and not isinstance(
                each.value, ast.Name | ast.Attribute
            ):
                todo.append(each.value)  # `_TABLE["a"].check`: the table too
            continue
        todo.extend(ast.iter_child_nodes(each))


def _assigned_parts(target: ast.expr, value: ast.expr, name: str) -> list[ast.expr]:
    """What an assignment binds `name` to: the value, or its own item when a literal
    tuple is unpacked (the whole value for any other unpacking)."""
    if isinstance(target, ast.Name):
        return [value] if target.id == name else []
    if not any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(target)):
        return []
    if isinstance(target, ast.Tuple | ast.List) and isinstance(value, ast.Tuple | ast.List):
        plain = not any(isinstance(e, ast.Starred) for e in [*target.elts, *value.elts])
        if plain and len(target.elts) == len(value.elts):
            return [
                part
                for each, item in zip(target.elts, value.elts, strict=True)
                for part in _assigned_parts(each, item, name)
            ]
    return [value]


def _with_bound(partial: functools.partial[Any], node: ast.Call) -> ast.Call:
    """The call a partial makes: its bound positional arguments, then the call's;
    its bound keywords, updated by the call's."""
    keywords: dict[str | None, ast.expr] = {
        name: _bound_value(value) for name, value in partial.keywords.items()
    }
    for kw in node.keywords:
        keywords[kw.arg] = kw.value  # a splat stays a splat, which no quiet shape takes
    return ast.Call(
        func=node.func,
        args=[*(_bound_value(value) for value in partial.args), *node.args],
        keywords=[ast.keyword(arg=name, value=value) for name, value in keywords.items()],
    )


def _quiet(foreign: str, node: ast.Call, tree: ast.AST, scope: dict[str, object]) -> bool:
    """Whether a call is on `_QUIET_CALLS`, in the shape its entry allows."""
    check = _QUIET_WHEN.get(foreign)
    return foreign in _QUIET_CALLS and (check is None or check(node, tree, scope))


def _message_texts(
    arg: ast.expr,
    scope: dict[str, object],
    bindings: dict[str, list[ast.AST]] | None = None,
    following: frozenset[str] = frozenset(),
) -> Iterator[str]:
    """The text an exception's message argument can hold.

    A local name is followed to its one plain assignment; one bound any other
    way (a parameter, a loop), or one that leads back to itself, can't be read.
    A module-level str is read as is.
    """
    local = bindings or {}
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
    elif isinstance(arg, ast.Name) and arg.id in local:
        how = local[arg.id]
        if (
            arg.id not in following
            and len(how) == 1
            and isinstance(how[0], ast.Assign | ast.AnnAssign)
        ):
            value = how[0].value
            if value is not None:
                yield from _message_texts(value, scope, bindings, following | {arg.id})
                return
        yield f"<unreadable {ast.unparse(arg)}>"
    elif isinstance(arg, ast.Name) and isinstance(scope.get(arg.id), str):
        yield cast("str", scope[arg.id])
    elif (
        isinstance(arg, ast.Subscript)
        and isinstance(arg.value, ast.Name)
        and arg.value.id not in local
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


def _init_texts(error: type[BaseException], ctx: _Context) -> Iterator[str]:
    """The message an app exception writes for itself, or a reason it can't be read.

    Reads every app `__init__` up the class's chain (a parent can rewrite what
    its child hands it), and the code in each. An app `__str__`, `__new__` or
    metaclass `__call__` is refused, and so is an `__init__` from a library
    exception other than the builtins, which can write its own words.
    """
    str_owner = next(k for k in error.__mro__ if "__str__" in vars(k))
    if _owned(str_owner):
        yield f"<unreadable message of {error.__name__}: {str_owner.__name__} has its own __str__>"
    for owner in error.__mro__:
        if "__new__" in vars(owner) and _owned(owner):
            yield f"<unreadable message of {error.__name__}: {owner.__name__} has its own __new__>"
    meta_call = next(vars(k)["__call__"] for k in type(error).__mro__ if "__call__" in vars(k))
    if meta_call is not type.__call__:
        yield f"<unreadable message of {error.__name__}: its metaclass has its own __call__>"
    for owner in error.__mro__:
        if "__init__" not in vars(owner):
            continue
        if _owned(owner):
            yield from _one_init_texts(owner, error, ctx)
        elif owner.__module__ != "builtins":
            yield f"<unreadable message of {error.__name__}: {owner.__name__} writes its own>"
            return


def _one_init_texts(owner: type, error: type[BaseException], ctx: _Context) -> Iterator[str]:
    """What one app `__init__` hands its base or sets as `self.message` / `self.args`.

    A parameter it passes on untouched was read at the call. One with a default
    isn't: a call can leave it out, so the default is read instead.
    """
    init = vars(owner)["__init__"]
    try:
        source = inspect.getsource(init)
    except OSError, TypeError:
        yield f"<unreadable source of {owner.__name__}.__init__>"
        return
    func_def = ast.parse(textwrap.dedent(source)).body[0]
    if not isinstance(func_def, ast.FunctionDef):
        yield f"<unreadable {owner.__name__}.__init__: it isn't a def>"
        return
    scope = cast("dict[str, object]", init.__globals__)
    bindings = _bindings(func_def)
    a = func_def.args
    positional = [*a.posonlyargs, *a.args]
    defaults: dict[str, ast.expr] = dict(
        zip(
            [p.arg for p in positional[len(positional) - len(a.defaults) :]],
            a.defaults,
            strict=True,
        )
    )
    for param, default in zip(a.kwonlyargs, a.kw_defaults, strict=True):
        if default is not None:
            defaults[param.arg] = default
    params = {p.arg for p in [*positional, *a.kwonlyargs, a.vararg, a.kwarg] if p}
    stored = {
        n.id for n in ast.walk(func_def) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    }
    # A parameter the __init__ never rewrites, with no default, is the caller's text.
    passed_on = params - stored - set(defaults)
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
                # `self.args = ("...",)` sets the message as a tuple of its parts.
                value = node.value
                message = list(value.elts) if isinstance(value, ast.Tuple) else [value]
        for arg in message:
            inner = arg.value if isinstance(arg, ast.Starred) else arg
            if isinstance(inner, ast.Name) and inner.id in passed_on:
                continue
            if isinstance(inner, ast.Name) and inner.id in defaults and inner.id not in stored:
                default = defaults[inner.id]
                if not (isinstance(default, ast.Constant) and default.value is None):
                    yield from _message_texts(default, scope)
                continue
            yield from _message_texts(inner, scope, bindings)
    code = _own_code(init)
    if code is not None:
        yield from _raised_texts(code, error, ctx)


def _call_texts(
    call: ast.Call, scope: dict[str, object], bindings: dict[str, list[ast.AST]] | None = None
) -> Iterator[str]:
    """The text of a call's arguments; a message can go in by keyword too."""
    for arg in [*call.args, *(kw.value for kw in call.keywords)]:
        yield from _message_texts(arg, scope, bindings)


def _raised_texts(
    func: Callable[..., Any],
    owner: type,
    ctx: _Context,
    handler: str | None = None,
    value_hint: tuple[str, object] | None = None,
) -> Iterator[str]:
    """The text of everything a validator can raise, read through the code it calls,
    and a reason for every piece of it the sweep can't read (see `_Walker`).

    `handler` is a wrap validator's inner-schema callable, which isn't read here.
    `value_hint` types an after validator's unannotated value parameter.
    """
    # By class too: `self.check()` in a shared `__call__` is each subclass's own.
    if (func, owner) in ctx.seen:
        return
    ctx.seen.add((func, owner))
    yield from _Walker(func, owner, ctx, handler, value_hint).run()


def _typed_parts(annotation: object) -> Iterator[tuple[object, object]]:
    """Every type and Annotated extra a field's type holds, through Optional, list and
    aliases, each extra with the type it sits on (None for a type)."""
    if isinstance(annotation, TypeAliasType):
        yield from _typed_parts(annotation.__value__)
        return
    yield annotation, None
    if typing.get_origin(annotation) is Annotated:
        inner = typing.get_args(annotation)[0]
        meta = cast("tuple[object, ...]", getattr(annotation, "__metadata__", ()))
        yield from ((extra, inner) for extra in meta)
        yield from _typed_parts(inner)
        return
    for arg in typing.get_args(annotation):
        yield from _typed_parts(arg)


def _annotation_parts(annotation: object) -> Iterator[object]:
    """Every type and Annotated extra a field's type holds, through Optional, list and aliases."""
    return (part for part, _ in _typed_parts(annotation))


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


def _input_classes(model: type[BaseModel]) -> set[type]:
    """The classes a model's input can hold: the model, and its fields' types at any depth."""
    found: set[type] = set()
    queue: list[type] = [model]
    while queue:
        current = queue.pop()
        if current in found:
            continue
        found.add(current)
        for field in getattr(current, "model_fields", {}).values():
            for part in _annotation_parts(field.annotation):
                if isinstance(part, type):
                    queue.append(part)
    return found


def _typed_arms(hint: object) -> list[object]:
    """The arms of an annotation that say what a value is. `Any`, `object`, a bare
    TypeVar, a forward reference that didn't resolve and a missing annotation say
    nothing, so they add nothing (as an unknown field name doesn't)."""
    if isinstance(hint, TypeAliasType):
        try:
            return _typed_arms(hint.__value__)
        except NameError:
            return []
    origin = typing.get_origin(hint)
    if origin is Annotated:
        return _typed_arms(typing.get_args(hint)[0])
    if origin in (typing.Union, types.UnionType):
        return [arm for arg in typing.get_args(hint) for arm in _typed_arms(arg)]
    if hint is None or hint is typing.Any or hint is object:
        return []
    if isinstance(hint, typing.TypeVar | typing.ForwardRef | str):
        return []
    return [hint]


def _field_hints(owner: type[BaseModel], fields: tuple[str, ...]) -> list[object]:
    """The typed arms of the fields a field validator names: every field for `"*"`.
    A name the model doesn't have (`check_fields=False`) adds nothing."""
    known = getattr(owner, "model_fields", {})
    names = list(known) if "*" in fields else [name for name in fields if name in known]
    return [arm for name in names for arm in _typed_arms(known[name].annotation)]


def _value_hint(
    func: Callable[..., Any], mode: str, hints: Iterable[object]
) -> tuple[str, object] | None:
    """An after-mode validator's value parameter and the type it has by then: the
    field's (a union for several). A before, wrap or plain one gets raw input, so
    it stays untyped."""
    hints = list(hints)
    if mode != "after" or not hints:
        return None
    params = list(inspect.signature(func).parameters)
    if not params:
        return None
    try:
        return params[0], functools.reduce(operator.or_, hints)
    except TypeError:  # annotations that can't be joined leave it untyped
        return None


def _validator_texts(
    func: object, mode: str, owner: type[BaseModel], hints: Iterable[object] = ()
) -> Iterator[str]:
    """What one validator function can say, or why it can't be read."""
    own = _own_code(func)
    if own is None or own.__name__ == "<lambda>":
        yield f"<unreadable validator {func!r}>"
        return
    validator = cast("Callable[..., Any]", func)
    ctx = _Context(_input_classes(owner))
    hint = _value_hint(validator, mode, hints)
    yield from _raised_texts(validator, owner, ctx, _handler_name(validator, mode), hint)
    yield from ctx.settle()


def _field_parts_texts(model: type[BaseModel]) -> Iterator[str]:
    """The Annotated validators on every field, and a refusal for a type that checks itself."""
    for name, field in model.model_fields.items():
        # An extra on the field itself sits on the field's type; a nested one on its own.
        parts = [*((extra, field.annotation) for extra in field.metadata)]
        for part, typed in [*parts, *_typed_parts(field.annotation)]:
            mode = _ANNOTATED_VALIDATORS.get(type(part))
            if mode is not None:
                validator = cast("AfterValidator", part)
                hints = [] if typed is None else _typed_arms(typed)
                yield from _validator_texts(validator.func, mode, model, hints)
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
    for decorator in decorators.model_validators.values():
        texts.extend(_validator_texts(decorator.func, decorator.info.mode, model))
    for decorator in decorators.field_validators.values():
        hints = _field_hints(model, tuple(decorator.info.fields))
        texts.extend(_validator_texts(decorator.func, decorator.info.mode, model, hints))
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


class _ProbeError(ValueError):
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
        _make_closure_probe(),
        _ImportsSomethingMissing,
        _ImportsRelatively,
        _CallsAMissingMethod,
        _CallsOnAHidingLocal,
        _CallsAMissingDeepHelper,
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


@pytest.mark.parametrize("model", [_ImportsSomethingMissing, _ImportsRelatively])
def test_an_import_that_fails_says_so(model: type[BaseModel]) -> None:
    """The failed import is the reason, not just the name it would have bound."""
    assert any(text.startswith("<unreadable import") for text in _texts_of(model))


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


# Call 4 probes: one per shape the sweep used to skip without a word. Each row is
# either read (its words come out) or refused (the sweep says it can't read it).

_REFUSED = "refused"


class _DefaultMessageError(ValueError):
    def __init__(self, message: str = "Words from a default") -> None:
        super().__init__(message)


class _KeywordDefaultError(ValueError):
    def __init__(self, *, detail: str = "Words from a keyword default") -> None:
        super().__init__(detail)


class _RaisesADefaultMessage(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        if self:
            raise _DefaultMessageError()
        raise _KeywordDefaultError()


class _WrappingError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(f"Words before {reason}")


class _WrappedError(_WrappingError):
    def __init__(self) -> None:
        super().__init__("Words from the child")


class _RaisesThroughAParent(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _WrappedError()


class _ArgsError(ValueError):
    def __init__(self) -> None:
        super().__init__()
        self.args = ("Words set as the args",)


class _RaisesAnArgsError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _ArgsError()


class _UnpacksInput(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        hours, minutes = value.split(":")
        return hours + minutes


class _ShoutingProperty(BaseModel):
    @property
    def loud(self) -> str:
        raise ValueError("Words from a property")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        if self.loud:
            return self
        return self


class _Holder:
    @property
    def words(self) -> str:
        raise ValueError("Words from a holder's property")


def _find_holder():  # noqa: ANN202  # no hint on purpose: the sweep can't type what it returns
    return _Holder()


class _ReadsAnUntypedProperty(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        holder = _find_holder()
        if holder.words:
            return self
        return self


class _Picky:
    def __eq__(self, other: object) -> bool:
        raise ValueError("Words from a dunder")

    __hash__ = None  # pyright: ignore[reportAssignmentType]  # an __eq__ class isn't hashable


_PICKY = _Picky()


class _ComparesWithADunder(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        if _PICKY == value:
            return value
        return value


class _Shelf:
    def get(self, key: str) -> str:
        raise ValueError("Words from an app get")


def _find_shelf():  # noqa: ANN202  # no hint on purpose: the sweep can't type what it returns
    return _Shelf()


class _CallsAnAppGet(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        shelf = _find_shelf()
        return shelf.get(value)


class _NewBuilt:
    def __new__(cls, value: str) -> Self:
        if not value:
            raise ValueError("Words from __new__")
        return super().__new__(cls)


class _Meta(type):
    def __call__(cls, *args: object, **kwargs: object) -> object:
        raise ValueError("Words from a metaclass")


class _MetaBuilt(metaclass=_Meta):
    pass


class _BuildsThroughNewAndAMetaclass(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _NewBuilt(value)
        _MetaBuilt()
        return value


class _NewError(ValueError):
    def __new__(cls, *args: object) -> Self:
        return super().__new__(cls, "Words nobody reads")


class _RaisesANewError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _NewError("Words at the raise")


class _DividesByInput(BaseModel):
    x: int = 1

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        return 100 // value


class _ShiftsADate(BaseModel):
    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        return None if value is None else value + timedelta(days=1)


class _OperatesQuietly(BaseModel):
    """The operator shapes that stay quiet: plain arithmetic and a fixed divisor."""

    x: int = 1

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        when = date(2026, 1, 1) + timedelta(days=1)
        return value * 2 + value // 4 + value % 11 - when.day


class _SlotTable(dict[str, str]):
    pass


class _Code(int):
    pass


class _BuildsOnADictBase(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _SlotTable(cast("Any", value))
        return value


class _BuildsOnAnIntBase(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _Code(value)
        return value


@dataclasses.dataclass(init=False)
class _HandInit:
    value: str

    def __init__(self, value: str) -> None:
        if not value:
            raise ValueError("Words from a hand-written init")
        self.value = value


class _BuildsAHandInitDataclass(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return _HandInit(value).value


@pydantic_dataclass
class _PydanticRecord:
    x: int


class _BuildsAPydanticDataclass(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _PydanticRecord(x=cast("Any", value))
        return value


class _ReplacesADateWithNumbers(BaseModel):
    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        return None if value is None else value.replace(2029, 2)


class _StrOfAStarredInput(BaseModel):
    x: bytes = b""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: bytes) -> bytes:
        str(*cast("Any", value))
        return value


class _LoadsAReboundHandle(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        with _PROBE_DATA.open(encoding="utf-8") as handle:
            handle = cast("Any", value)
            json.load(handle)
        return value


class _Shouter:
    def shout(self, words: str) -> None:
        raise ValueError("Words from an instance's method")


class _OtherShouter:
    def shout(self, words: str) -> None:
        raise ValueError("Words from another instance's method")


_SHOUTER = _Shouter()
_OTHER_SHOUTER = _OtherShouter()


class _CallsAnInstanceMethod(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _SHOUTER.shout("literal")
        return self


class _CallsAnInstanceMethodThroughAModule(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _THIS._OTHER_SHOUTER.shout("literal")
        return self


#: Call 4, one row per shape: the probe, and the words it says, _REFUSED, or a
#: piece of the refusal it has to give.
_LATENT_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    (
        "exception __init__ default message",
        _RaisesADefaultMessage,
        ["Words from a default", "Words from a keyword default"],
    ),
    (
        "only the nearest app __init__ read",
        _RaisesThroughAParent,
        ["Words before {reason}", "Words from the child"],
    ),
    ("the self.args branch", _RaisesAnArgsError, ["Words set as the args"]),
    ("tuple unpacking of input", _UnpacksInput, _REFUSED),
    ("a property getter on self", _ShoutingProperty, ["Words from a property"]),
    (
        "a property getter on an untyped value",
        _ReadsAnUntypedProperty,
        ["Words from a holder's property"],
    ),
    ("an implicit dunder", _ComparesWithADunder, ["Words from a dunder"]),
    ("the method allowlist matching any receiver", _CallsAnAppGet, ["Words from an app get"]),
    (
        "__new__ and a metaclass __call__",
        _BuildsThroughNewAndAMetaclass,
        ["Words from __new__", "Words from a metaclass"],
    ),
    ("an exception's own __new__", _RaisesANewError, _REFUSED),
    # Read like a bare name's (fix 6): it has no constructor of its own to say anything.
    ("chained class construction", _BuildsAnOwnedClass, []),
    ("an operator that raises on its value", _DividesByInput, _REFUSED),
    ("date arithmetic on input", _ShiftsADate, _REFUSED),
    ("plain operators", _OperatesQuietly, []),
    ("a constructor from dict", _BuildsOnADictBase, "_SlotTable: its __new__ comes from dict"),
    ("a constructor from int", _BuildsOnAnIntBase, "_Code: its __new__ comes from int"),
    (
        "@dataclass(init=False) with its own __init__",
        _BuildsAHandInitDataclass,
        ["Words from a hand-written init"],
    ),
    ("a pydantic dataclass", _BuildsAPydanticDataclass, _REFUSED),
    ("value.replace(a, b) on a date", _ReplacesADateWithNumbers, _REFUSED),
    ("str(*value)", _StrOfAStarredInput, _REFUSED),
    ("json.load on a handle bound again", _LoadsAReboundHandle, _REFUSED),
    (
        "an app method behind a module-level instance",
        _CallsAnInstanceMethod,
        ["Words from an instance's method"],
    ),
    (
        "an app method behind an instance through a module",
        _CallsAnInstanceMethodThroughAModule,
        ["Words from another instance's method"],
    ),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _LATENT_ROWS],
)
def test_every_latent_shape_is_read_or_refused(
    model: type[BaseModel], expected: list[str] | str
) -> None:
    _assert_texts(_texts_of(model), expected)


def _assert_texts(texts: list[str], expected: list[str] | str) -> None:
    """Exactly these words, any refusal (_REFUSED), or a refusal saying this."""
    if expected == _REFUSED:
        assert any(text.startswith("<unreadable") for text in texts), texts
    elif isinstance(expected, str):
        assert any(text.startswith("<unreadable") and expected in text for text in texts), texts
    else:
        assert sorted(set(texts)) == sorted(expected)


# Shapes with no rule at all fail too, so a new one can't slip through.


class _DefinesAFunction(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        def inner() -> None:
            raise ValueError("bad_field")

        return self


class _UsesAMatch(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        match value:
            case "a":
                return value
        return value


class _UsesALambda(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        checks = [lambda v: v]
        return value if checks else value


class _FormatsInputWithASpec(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return f"{value:>10d}"


class _DeletesAnAttribute(BaseModel):
    """Refused until fix 8; now pydantic's `__delattr__` is handed the model, so every
    method it has is read."""

    x: str = ""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        del self.x
        return self

    def words(self) -> str:
        raise AssertionError("Words from a model whose field is deleted")


class _DeletesAList(BaseModel):
    """A `del` of several targets at once has no rule (one attribute's del does)."""

    x: str = ""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        first, second = 1, 2
        del [first, second]  # pyright: ignore[reportGeneralTypeIssues]  # the shape under test
        return self


@pytest.mark.parametrize(
    "model",
    [_DefinesAFunction, _UsesAMatch, _UsesALambda, _FormatsInputWithASpec, _DeletesAList],
    ids=lambda m: m.__name__,
)
def test_a_shape_the_sweep_has_no_rule_for_fails(model: type[BaseModel]) -> None:
    texts = _texts_of(model)
    assert any(text.startswith("<unreadable") for text in texts), texts


class _FormatsAnIntWithASpec(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        code = ord(value[:1] or " ")
        return f"{code:02x}"


class _RaisesA500(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise RuntimeError("broken_registry says no")


def test_an_int_format_spec_and_a_500s_words_pass() -> None:
    """A spec on ord()'s int can't fail, and a RuntimeError is a 500 whose words
    nobody sees: only ValueError and AssertionError reach the banner."""
    assert _texts_of(_FormatsAnIntWithASpec) == []
    assert _texts_of(_RaisesA500) == []


# Fix round 1 probes. The first group closes holes the round 17a review found;
# the second pins each walker rule (one probe per rule, so dropping a rule
# fails a test instead of passing in silence).


class _Asserts:
    def __init__(self, value: str) -> None:
        assert value, "Words from an assert in a constructor"


class _Checker:
    def check(self, value: str) -> None:
        raise AssertionError("Words from a guarded method")


_CHECKER = _Checker()


class _GuardsAppCode(BaseModel):
    """A try that catches ValueError doesn't stop an AssertionError from app code."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            _Asserts(value)
            _CHECKER.check(value)
        except ValueError:
            pass
        return value


class _ShoutingDescriptor:
    def __get__(self, owner: object, kind: type | None = None) -> str:
        raise ValueError("Words from a descriptor")


class _WithADescriptor:
    loud = _ShoutingDescriptor()


class _WithALibraryDescriptor:
    def _quiet(self) -> None:
        """A partialmethod's __get__ is library code the sweep doesn't know."""

    odd = functools.partialmethod(_quiet)


_DESCRIBED = _WithADescriptor()
_ODD = _WithALibraryDescriptor()


class _ReadsADescriptor(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        if _DESCRIBED.loud:
            return self
        return self


class _ReadsALibraryDescriptor(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _ = _ODD.odd
        return self


class _GetsAProperty(BaseModel):
    @property
    def loud(self) -> str:
        raise ValueError("Words from a property read by getattr")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        getattr(self, "loud")  # noqa: B009  # the shape under test
        return self


class _GetsAnyProperty(BaseModel):
    x: str = ""

    @property
    def loud(self) -> str:
        raise ValueError("Words from a property a built name reaches")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        getattr(self, self.x)
        return self


class _FormatsWithABuiltSpec(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        code = ord(value[:1] or " ")
        return f"{code:{value}}"


class _Base:
    def check(self, value: str) -> None:
        """Quiet here; a subclass says more."""

    @property
    def label(self) -> str:
        return ""


class _Loud(_Base):
    def check(self, value: str) -> None:
        raise ValueError("Words from an override")

    @property
    def label(self) -> str:
        raise ValueError("Words from an overriding property")


def _find_base() -> _Base:
    return _Loud()


class _CallsAnOverride(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        found = _find_base()
        found.check(value)
        return found.label


class _Computed(BaseModel):
    x: int = 0

    @computed_field
    @property
    def doubled(self) -> int:
        raise ValueError("Words from a computed field")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        self.model_dump()
        return self


class _InnerSerialized(BaseModel):
    x: int = 0

    @field_serializer("x")
    def _ser(self, value: int) -> int:
        raise ValueError("Words from a nested serializer")


class _DumpsANestedSerializer(BaseModel):
    inner: _InnerSerialized | None = None

    @model_validator(mode="after")
    def _rule(self) -> Self:
        self.model_dump()
        return self


def _shouting_decorator(func: Callable[[str], str]) -> Callable[[str], str]:
    @functools.wraps(func)
    def wrapper(value: str) -> str:
        if not value:
            raise ValueError("Words from a wrapper")
        return func(value)

    return wrapper


@_shouting_decorator
def _wrapped_helper(value: str) -> str:
    return value


@functools.singledispatch
def _dispatched(value: object) -> object:
    return value


@_dispatched.register
def _(value: str) -> object:
    raise ValueError("bad_field from an overload")


class _CallsAWrappedHelper(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return _wrapped_helper(value)


class _CallsASingleDispatch(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _dispatched(value)
        return value


_ONE_DAY = timedelta(days=1)


class _ShiftsByAConstant(BaseModel):
    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        return None if value is None else value + _ONE_DAY


class _ShiftsByALocal(BaseModel):
    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        step = timedelta(days=1)
        return None if value is None else value + step


class _ShiftsByAProduct(BaseModel):
    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        return None if value is None else value - timedelta(days=1) * 400


class _Callable:
    def __call__(self) -> None:
        raise ValueError("Words from __call__")


_CALL = _Callable()


class _CallsAnInstance(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _CALL()
        return self


class _ParsesLazily(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            numbers = (int(part) for part in value.split(","))
        except ValueError:
            raise ValueError("Words for a bad number") from None
        return str(sum(numbers))


class _SplitsOnInput(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return "".join(["a"]).split(value)[0]


class _NonDataDescriptor:
    def __get__(self, owner: object, kind: type | None = None) -> str:
        raise ValueError("Words from a non-data descriptor")


class _HoldsANonDataDescriptor:
    thing = _NonDataDescriptor()


_HOLDS = _HoldsANonDataDescriptor()


class _ReadsANonDataDescriptor(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        if _HOLDS.thing:
            return self
        return self


_FIX_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    (
        "R1-M3/F-3 app code under except ValueError",
        _GuardsAppCode,
        ["Words from an assert in a constructor", "Words from a guarded method"],
    ),
    ("R1-M4 an app descriptor", _ReadsADescriptor, ["Words from a descriptor"]),
    ("R1-M4 a library descriptor", _ReadsALibraryDescriptor, "partialmethod descriptor"),
    ("F-4 getattr with a literal", _GetsAProperty, ["Words from a property read by getattr"]),
    (
        "F-4 getattr with a built name",
        _GetsAnyProperty,
        ["Words from a property a built name reaches"],
    ),
    ("R1-M5 a format spec built at run time", _FormatsWithABuiltSpec, "built at run time"),
    (
        "F-2 a typed value's subclass override",
        _CallsAnOverride,
        ["Words from an override", "Words from an overriding property"],
    ),
    ("F-5 model_dump with a computed field", _Computed, "has a serializer of its own"),
    ("F-5 model_dump of a nested serializer", _DumpsANestedSerializer, "has a serializer"),
    ("F-6 a functools.wraps wrapper", _CallsAWrappedHelper, "call to func"),
    ("F-6 singledispatch", _CallsASingleDispatch, _REFUSED),
    ("F-8 a module-level timedelta", _ShiftsByAConstant, "date arithmetic"),
    ("F-8 a local timedelta", _ShiftsByALocal, "date arithmetic"),
    ("F-8 a timedelta product", _ShiftsByAProduct, "date arithmetic"),
    ("F-9 a callable instance", _CallsAnInstance, ["Words from __call__"]),
    ("F-10 a lazy generator", _ParsesLazily, "builtins.int"),
    ("F-10 an empty separator", _SplitsOnInput, ".split"),
    (
        "F-10 a non-data descriptor on a module instance",
        _ReadsANonDataDescriptor,
        ["Words from a non-data descriptor"],
    ),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _FIX_ROWS],
)
def test_each_fix_round_hole_is_read_or_refused(
    model: type[BaseModel], expected: list[str] | str
) -> None:
    _assert_texts(_texts_of(model), expected)


def test_the_wrapper_is_read_as_well_as_refused() -> None:
    assert "Words from a wrapper" in _texts_of(_CallsAWrappedHelper)


# One probe per walker rule. Each hides words (or a shape to refuse) in exactly
# one place the rule covers, so a rule that stops being applied fails its row.
# An exception built anywhere is read as a possible error factory, so
# `ValueError("Words in X")` in an expression shows the walker reached X.


class _RecursesEverywhere(BaseModel):
    """Every statement and expression position the walker walks into."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:  # noqa: C901, PLR0912, PLR0915  # one shape per line
        if value:
            pass
        else:
            raise ValueError("Words in an else")
        while ValueError("Words in a while test"):
            break
        try:
            pass
        except TypeError:
            raise ValueError("Words in a handler") from None
        else:
            raise ValueError("Words in a try else")
        try:
            pass
        finally:
            ValueError("Words in a finally")
        for _ in [ValueError("Words in a loop iterable")]:
            ValueError("Words in a loop body")
        else:
            ValueError("Words in a loop else")
        with contextlib.nullcontext(ValueError("Words in a with")):
            ValueError("Words in a with body")
        _ = [ValueError("Words in a comprehension element") for _ in value]
        _ = [v for v in [ValueError("Words in a comprehension iterable")]]
        _ = [v for v in value if ValueError("Words in a comprehension condition")]
        _ = {v: ValueError("Words in a dict comprehension") for v in value}
        _ = {"k": ValueError("Words in a dict value")}
        _ = {ValueError("Words in a dict key"): 1}
        _ = value or ValueError("Words in a bool op")
        _ = not ValueError("Words in a not")
        _ = "" + str(ValueError("Words in a sum"))
        _ = value == str(ValueError("Words in a compare"))
        _ = 1 if value else ValueError("Words in an if-else expression")
        _ = _PROBE_RULES[str(ValueError("Words in a subscript"))]
        _ = value[len(str(ValueError("Words in a slice"))) :]
        _ = [*[ValueError("Words in a starred")]]
        _ = (w := ValueError("Words in a walrus"))
        total = ""
        total += str(ValueError("Words in an augmented assignment"))
        typed: object = ValueError("Words in an annotated assignment")
        _ = ValueError("Words in a receiver").with_traceback(None)
        _ = f"{ValueError('Words in an f-string')}"
        [_probe_tidy][len(str(ValueError("Words in a callee")))]()
        assert ValueError("Words in an assert test"), "Words from the assert"
        str(ValueError("Words in an expression statement"))
        if typed and total and w:
            raise ValueError("Words in a raise") from ValueError("Words in a cause")
        return str(ValueError("Words in a return"))


_EVERYWHERE = [
    "Words in an else",
    "Words in a while test",
    "Words in a handler",
    "Words in a try else",
    "Words in a finally",
    "Words in a loop iterable",
    "Words in a loop body",
    "Words in a loop else",
    "Words in a with",
    "Words in a with body",
    "Words in a comprehension element",
    "Words in a comprehension iterable",
    "Words in a comprehension condition",
    "Words in a dict comprehension",
    "Words in a dict value",
    "Words in a dict key",
    "Words in a bool op",
    "Words in a not",
    "Words in a sum",
    "Words in a compare",
    "Words in an if-else expression",
    "Words in a subscript",
    "Words in a slice",
    "Words in a starred",
    "Words in a walrus",
    "Words in an augmented assignment",
    "Words in an annotated assignment",
    "Words in a receiver",
    "Words in an f-string",
    "Words in a callee",
    "Words in an assert test",
    "Words from the assert",
    "Words in an expression statement",
    "Words in a raise",
    "Words in a cause",
    "Words in a return",
]


def test_the_walker_reaches_every_position() -> None:
    texts = _texts_of(_RecursesEverywhere)
    missing = [words for words in _EVERYWHERE if words not in texts]
    assert missing == []


class _PercentFormats(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return "%d" % cast("Any", value)  # noqa: UP031  # the shape under test


class _PowersBig(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        return value**5


class _DividesByZero(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        return value // 0


class _ReadsAMissingField(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        if self.nothere:  # pyright: ignore[reportAttributeAccessIssue]  # the probe reads nothing on purpose
            return self
        return self


class _AssignsAValidatedField(BaseModel):
    model_config = ConfigDict(validate_assignment=True)
    x: int = 0

    @model_validator(mode="after")
    def _rule(self) -> Self:
        self.x = 1
        return self


class _AugmentsAnItem(BaseModel):
    x: list[int] = []

    @model_validator(mode="after")
    def _rule(self) -> Self:
        self.x[0] += 1
        return self


class _UnpacksStarred(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        first, *_rest = value
        return first


class _UnpacksALongLiteral(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        first, second = 1, 2, 3  # pyright: ignore[reportAssignmentType]  # the shape under test
        return self if first and second else self


class _ZipsTheWrongWidth(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        for a, b, c in zip(value, value):  # noqa: B905  # pyright: ignore[reportAssignmentType]  # the shape under test
            return a + b + c
        return value


class _EnumeratesIntoThree(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        for a, b, c in enumerate(value):  # pyright: ignore[reportAssignmentType]  # the shape under test
            return str(a) + b + c
        return value


_PAIRS = (("a", "b"), ("c", "d"))


class _UnpacksATableIntoThree(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        for a, b, c in _PAIRS:  # pyright: ignore[reportAssignmentType]  # the shape under test
            return self if a and b and c else self
        return self


class _ItemShelf:
    def items(self) -> list[tuple[str, str, str]]:
        return []


def _find_item_shelf():  # noqa: ANN202  # no hint on purpose: the sweep can't type what it returns
    return _ItemShelf()


class _UnpacksAnAppItems(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        shelf = _find_item_shelf()
        for a, b in shelf.items():  # pyright: ignore[reportAssignmentType]  # the shape under test
            return self if a and b else self
        return self


class _UnpacksQuietly(BaseModel):
    """The unpackings that are understood: none refused."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        a, b = 1, 2
        for c, d in {"k": "v"}.items():
            a += len(c + d)
        for e, f in enumerate(value):
            b += e + len(f)
        for g, h in zip(value, value):  # noqa: B905  # strict=True raises ValueError
            a += len(g + h)
        for i, j in _PAIRS:
            b += len(i + j)
        return str(a + b)


class _LoadsOutsideTheWith(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        with _PROBE_DATA.open(encoding="utf-8") as handle:
            pass
        json.load(handle)
        return self


class _RaisesAnAssertionError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise AssertionError("Words from an AssertionError")


class _ChainBase:
    def __init__(self, value: str) -> None:
        if not value:
            raise ValueError("Words from the base's init")


class _ChainChild(_ChainBase):
    def __init__(self, value: str) -> None:
        super().__init__(value)
        if value == "x":
            raise ValueError("Words from the child's init")


class _BuildsAChain(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _ChainChild(value)
        return value


class _ParsingError(ValueError):
    def __init__(self, raw: str) -> None:
        super().__init__("Words from a parsing error")
        self.number = int(raw)


class _RaisesAParsingError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _ParsingError("1")


class _BuildsAPydanticDataclassFromLiterals(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _PydanticRecord(x=1)
        return self


_PICKIES = [_Picky()]


class _ComparesThroughAContainer(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        for picky in _PICKIES:
            if picky == value:
                return value
        return value


class _Dynamic:
    def __getattr__(self, name: str) -> object:
        raise ValueError("Words from __getattr__")


def _find_dynamic():  # noqa: ANN202  # no hint on purpose
    return _Dynamic()


class _ReadsThroughGetattr(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        if _find_dynamic().anything:
            return self
        return self


class _Hinted:
    @property
    def loud(self) -> str:
        raise ValueError("Words from a hinted return's property")


def _hinted() -> _Hinted:
    return json.loads("null")  # the hint is the only place this names _Hinted


class _ReadsAReturnHint(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        found = [_hinted()][0]
        if found.loud:
            return self
        return self


class _ParamHinted:
    @property
    def loud(self) -> str:
        raise ValueError("Words from a parameter hint's property")


def _takes_hinted(thing: _ParamHinted) -> None:
    if [thing][0].loud:
        return


class _ReadsAParameterHint(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _takes_hinted(cast("Any", None))
        return self


class _InputThing(BaseModel):
    @property
    def loud(self) -> str:
        raise ValueError("Words from an input's property")


class _ReadsAnInputClass(BaseModel):
    thing: _InputThing | None = None

    @model_validator(mode="after")
    def _rule(self) -> Self:
        if [self.thing][0].loud:  # pyright: ignore[reportOptionalMemberAccess]  # the shape under test
            return self
        return self


class _AsyncShelf:
    async def get(self, key: str) -> str:
        raise ValueError("bad_field from an async body")


def _find_async_shelf():  # noqa: ANN202  # no hint on purpose
    return _AsyncShelf()


class _CallsAnAsyncMethod(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        shelf = _find_async_shelf()
        _ = shelf.get("x")
        return self


class _SuperRuleBase(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        return self


class _CallsSuperOfTheSameName(_SuperRuleBase):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        super()._rule()  # pyright: ignore[reportCallIssue]  # the shape under test
        return self


class _RaisesALibraryValueError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise json.JSONDecodeError("Words", "doc", 0)


class _RaisesAComputedMessage(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        raise ValueError(str(value))


_UNSOURCED_INIT: dict[str, Any] = {"__name__": __name__}
exec(
    "class _UnsourcedBuilt:\n"
    "    def __init__(self, value):\n"
    "        raise ValueError('bad_field nobody reads')\n"
    "class _UnsourcedMeta(type):\n"
    "    def __call__(cls, *args):\n"
    "        raise ValueError('bad_field nobody reads')\n",
    _UNSOURCED_INIT,
)
_UnsourcedBuilt = cast("type", _UNSOURCED_INIT["_UnsourcedBuilt"])
_UnsourcedMeta = cast("type", _UNSOURCED_INIT["_UnsourcedMeta"])
_UnsourcedMetaBuilt = _UnsourcedMeta("_UnsourcedMetaBuilt", (), {"__module__": __name__})


class _BuildsAnUnsourcedClass(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _UnsourcedBuilt(value)
        return value


class _BuildsWithAnUnsourcedMetaclass(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _UnsourcedMetaBuilt()
        return self


class _MetaError(type):
    def __call__(cls, *args: object) -> Any:  # noqa: ANN401  # it builds whatever the class is
        return super().__call__(*args)


class _MetaclassError(ValueError, metaclass=_MetaError):
    pass


class _RaisesAnErrorWithAMetaclass(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _MetaclassError("Words at the raise")


class _AssignedInitError(ValueError):
    __init__ = ValueError.__init__


class _LambdaInitError(ValueError):
    __init__ = lambda self, *args: ValueError.__init__(cast("Any", self), "bad_field")  # noqa: E731  # the shape under test


class _RaisesALambdaInitError(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _LambdaInitError()


class _CallsAChainThatStops(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _THIS._ProbeTools.nothing()
        return self


#: One row per rule: the probe, and the words it says, _REFUSED, or a piece of the refusal.
_RULE_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    ("% formatting on a string", _PercentFormats, "% formatting"),
    ("a power above the limit", _PowersBig, "this operator"),
    ("a zero divisor", _DividesByZero, "this operator"),
    ("self.x that isn't there", _ReadsAMissingField, "isn't on _ReadsAMissingField"),
    ("assigning with validate_assignment", _AssignsAValidatedField, "validates it"),
    ("an augmented assignment to an item", _AugmentsAnItem, "augmented assignment"),
    ("a starred unpacking", _UnpacksStarred, "starred unpacking"),
    ("a literal of the wrong length", _UnpacksALongLiteral, "too many values"),
    ("zip of the wrong width", _ZipsTheWrongWidth, "too many values"),
    ("enumerate into three", _EnumeratesIntoThree, "too many values"),
    ("a module table into three", _UnpacksATableIntoThree, "too many values"),
    ("items on an app class", _UnpacksAnAppItems, "too many values"),
    ("the unpackings it understands", _UnpacksQuietly, []),
    ("json.load outside its with", _LoadsOutsideTheWith, "json.load"),
    (
        "an AssertionError reaches the banner",
        _RaisesAnAssertionError,
        ["Words from an AssertionError"],
    ),
    (
        "every __init__ up a built class's chain",
        _BuildsAChain,
        ["Words from the base's init", "Words from the child's init"],
    ),
    ("an exception __init__ is walked", _RaisesAParsingError, "builtins.int"),
    ("a pydantic dataclass from literals", _BuildsAPydanticDataclassFromLiterals, []),
    ("a module-level container's contents", _ComparesThroughAContainer, ["Words from a dunder"]),
    ("__getattr__ on an untyped value", _ReadsThroughGetattr, ["Words from __getattr__"]),
    ("a return hint names a class", _ReadsAReturnHint, ["Words from a hinted return's property"]),
    (
        "a parameter hint names a class",
        _ReadsAParameterHint,
        ["Words from a parameter hint's property"],
    ),
    ("the input's classes", _ReadsAnInputClass, ["Words from an input's property"]),
    ("an async method doesn't run", _CallsAnAsyncMethod, []),
    ("super() of the same name outside a constructor", _CallsSuperOfTheSameName, "super()"),
    (
        "a library exception's own __init__",
        _RaisesALibraryValueError,
        "JSONDecodeError writes its own",
    ),
    ("a computed message", _RaisesAComputedMessage, "<unreadable str(value)>"),
    ("an __init__ with no source", _BuildsAnUnsourcedClass, "_UnsourcedBuilt.__init__"),
    (
        "a metaclass __call__ with no source",
        _BuildsWithAnUnsourcedMetaclass,
        "_UnsourcedMeta.__call__",
    ),
    (
        "an exception's metaclass",
        _RaisesAnErrorWithAMetaclass,
        "its metaclass has its own __call__",
    ),
    ("an exception __init__ that isn't a def", _RaisesALambdaInitError, "it isn't a def"),
    ("a chain that stops resolving", _CallsAChainThatStops, "_THIS._ProbeTools.nothing"),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _RULE_ROWS],
)
def test_each_walker_rule_holds(model: type[BaseModel], expected: list[str] | str) -> None:
    _assert_texts(_texts_of(model), expected)


def test_an_unsourced_or_non_def_validator_is_refused() -> None:
    """The validator itself: no source, or something that isn't a def."""
    unsourced: dict[str, Any] = {"__name__": __name__}
    exec("def rule(cls, value):\n    return value\n", unsourced)
    texts = list(_raised_texts(unsourced["rule"], BaseModel, _Context(set())))
    assert texts == ["<unreadable source of rule>"]
    shout = lambda value: value  # noqa: E731  # a lambda's source line isn't a def
    texts = list(_raised_texts(shout, BaseModel, _Context(set())))
    assert texts == [
        "<unreadable test_an_unsourced_or_non_def_validator_is_refused.<locals>.<lambda>: it isn't a def>"
    ]


def _probe_tidy() -> None:
    """A quiet helper for the callee probe."""


class _CallsAnUnsourcedCallable(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _UNSOURCED_CALL()
        return self


exec(
    "class _UnsourcedCallable:\n    def __call__(self):\n        raise ValueError('bad_field')\n",
    _UNSOURCED_INIT,
)
_UNSOURCED_CALL = cast("Callable[[], None]", _UNSOURCED_INIT["_UnsourcedCallable"]())


class _CallsALibraryCallable(BaseModel):
    """An app class whose __call__ is a library one: refused, it can't be read."""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        _LIBRARY_CALL()
        return self


class _LibraryCallable:
    __call__ = staticmethod(print)


_LIBRARY_CALL = _LibraryCallable()


class _AliasedInit:
    __init__ = object.__init__


class _BuildsAnAliasedInit(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _AliasedInit()
        return self


class _SelfBase(BaseModel):
    @property
    def label(self) -> str:
        return ""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        if self.label:
            return self
        return self


class _SelfLoud(_SelfBase):
    @property
    def label(self) -> str:
        raise ValueError("Words from a subclass model's property")


class _Unrelated:
    @property
    def label(self) -> str:
        raise ValueError("Words from an unrelated class")


class _ReadsATypedLabel(BaseModel):
    """`label` on a typed value reads its class and subclasses, never _Unrelated's."""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        _ = _Unrelated
        if _find_base().label:
            return self
        return self


class _DynamicThing:
    @property
    def loud(self) -> str:
        raise ValueError("Words from an untyped value's property")


def _find_dynamic_thing():  # noqa: ANN202  # no hint on purpose
    return _DynamicThing()


class _GetsAnyPropertyUntyped(BaseModel):
    x: str = ""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        getattr(_find_dynamic_thing(), self.x)
        return self


class _GetsAnyPropertyOfASubclass(BaseModel):
    x: str = ""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        getattr(_find_base(), self.x)
        return self


_FLAG_TABLE = (("listed", "x"),)


class _GetsTableNames(BaseModel):
    """Only the names the table holds are read, not every property."""

    @property
    def listed(self) -> str:
        raise ValueError("Words from a listed property")

    @property
    def unlisted(self) -> str:
        raise ValueError("Words from an unlisted property")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        for flag, _link in _FLAG_TABLE:
            getattr(self, flag)
        return self


@functools.cache
def _cached_helper() -> None:
    raise ValueError("Words from a cached helper")


class _CallsACachedHelper(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _cached_helper()
        return self


class _ZipsStrictly(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return str(list(zip(value, value, strict=True)))


class _ShiftsByALocalProduct(BaseModel):
    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        step = timedelta(days=1) * 2
        return None if value is None else value + step


class _OddHolder:
    def _quiet(self) -> None:
        """A partialmethod's __get__ is library code the sweep doesn't know."""

    odd = functools.partialmethod(_quiet)


def _find_odd():  # noqa: ANN202  # no hint on purpose
    return _OddHolder()


class _ReadsAnUntypedLibraryDescriptor(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _ = _find_odd().odd
        return self


_MORE_RULE_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    ("an app callable with no source", _CallsAnUnsourcedCallable, "_UnsourcedCallable"),
    ("an app callable with a library __call__", _CallsALibraryCallable, "__call__ can't be read"),
    ("an __init__ that isn't the app's code", _BuildsAnAliasedInit, "_AliasedInit.__init__"),
    (
        "a subclass model overrides self's property",
        _SelfBase,
        ["Words from a subclass model's property"],
    ),
    (
        "a typed value reads only its own classes",
        _ReadsATypedLabel,
        ["Words from an overriding property"],
    ),
    (
        "getattr with a built name, untyped",
        _GetsAnyPropertyUntyped,
        ["Words from an untyped value's property"],
    ),
    (
        # getattr is handed the object, so every method is read (fix 8).
        "getattr with a built name, typed",
        _GetsAnyPropertyOfASubclass,
        ["Words from an override", "Words from an overriding property"],
    ),
    (
        "getattr with names from a table",
        _GetsTableNames,
        ["Words from a listed property", "Words from an unlisted property"],
    ),
    ("a cached helper is read through", _CallsACachedHelper, ["Words from a cached helper"]),
    ("zip with strict=True", _ZipsStrictly, "builtins.zip"),
    ("a local timedelta product", _ShiftsByALocalProduct, "date arithmetic"),
    ("an untyped value's library descriptor", _ReadsAnUntypedLibraryDescriptor, "partialmethod"),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _MORE_RULE_ROWS],
)
def test_each_further_walker_rule_holds(model: type[BaseModel], expected: list[str] | str) -> None:
    _assert_texts(_texts_of(model), expected)


class _InnerPlain(BaseModel):
    x: int = 0


class _InnerSubSerialized(_InnerPlain):
    @field_serializer("x")
    def _ser(self, value: int) -> int:
        raise ValueError("Words from a subclass's serializer")


class _DumpsAFieldWhoseSubclassSerializes(BaseModel):
    """The field could hold the subclass, whose serializer the dump would run."""

    inner: _InnerPlain | None = None

    @model_validator(mode="after")
    def _rule(self) -> Self:
        self.model_dump()
        return self


def test_model_dump_counts_a_nested_subclass_serializer() -> None:
    _assert_texts(_texts_of(_DumpsAFieldWhoseSubclassSerializes), "has a serializer")


# Fix round 2 probes: one per rule the round 17a re-review found unpinned, and
# the residues it found (R-3 to R-7, R-10).


class _SplitsBySepKeyword(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return value.split(sep=value)[0]


class _SplitsByInputWithAMax(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return value.split(value, 1)[0]


class _SplitsOnAnEmptyBytes(BaseModel):
    x: bytes = b""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: bytes) -> bytes:
        return value.split(b"")[0]


class _SplitsQuietly(BaseModel):
    """`.split(":", 1)` can't raise: a non-empty literal separator, a max split."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return value.split(":", 1)[0]


class _ZipsAStarredInput(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        return [str(pair) for pair in zip(*value)]  # noqa: B905  # the shape under test


class _Propped:
    @property
    def loud(self) -> str:
        raise ValueError("Words from a module instance's property")


_PROPPED = _Propped()


class _ReadsAModuleInstanceProperty(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _ = _PROPPED.loud
        return self


class _ReadsAComputedField(BaseModel):
    @computed_field
    @property
    def doubled(self) -> int:
        raise ValueError("Words from a computed field read in a validator")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        _ = self.doubled
        return self


class _LibraryGetDescriptor:
    __get__ = staticmethod(print)


class _HoldsALibraryGet:
    thing = _LibraryGetDescriptor()


_HOLDS_LIBRARY_GET = _HoldsALibraryGet()


class _ReadsALibraryGet(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _ = _HOLDS_LIBRARY_GET.thing
        return self


class _GetsOneProperty(BaseModel):
    """A literal name reads that property, not the others."""

    @property
    def loud(self) -> str:
        raise ValueError("Words from the named property")

    @property
    def other(self) -> str:
        raise ValueError("Words from another property")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        getattr(self, "loud", None)
        return self


_MIXED_TABLE = (("loud", "x"), (3, "y"))


class _GetsMixedTableNames(BaseModel):
    """A table with a non-str name: any property could be read."""

    @property
    def loud(self) -> str:
        raise ValueError("Words from the named property")

    @property
    def other(self) -> str:
        raise ValueError("Words from another property")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        for name, _ in _MIXED_TABLE:
            getattr(self, name)  # pyright: ignore[reportArgumentType]  # the shape under test
        return self


_LOUD_NAME = "loud"


class _GetsAModuleNamedProperty(BaseModel):
    """R-3: a module-level str as the name, in a function with a loop."""

    x: list[str] = []

    @property
    def loud(self) -> str:
        raise ValueError("Words from the named property")

    @property
    def other(self) -> str:
        raise ValueError("Words from another property")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        for _ in self.x:
            pass
        getattr(self, _LOUD_NAME)
        return self


class _TypedDynamic:
    def __getattr__(self, name: str) -> object:
        raise ValueError("Words from a typed __getattr__")


def _find_typed_dynamic() -> _TypedDynamic:
    return _TypedDynamic()


class _GetsFromATypedDynamic(BaseModel):
    x: str = ""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        getattr(_find_typed_dynamic(), self.x)
        return self


class _GetsFromAnUntypedDynamic(BaseModel):
    x: str = ""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        getattr(_find_dynamic(), self.x)
        return self


class _ShiftsAFixedDateByInput(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        return (date(2026, 1, 1) + timedelta(days=1) * value).day


class _ShiftsAFixedDateByAFixedProduct(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        return (date(2026, 1, 1) + timedelta(days=1) * 2).day + value


class _Tree(BaseModel):
    child: _Tree | None = None

    @model_validator(mode="after")
    def _rule(self) -> Self:
        self.model_dump()
        return self


class _GuardsALibraryMethod(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            value.index(":")
            cast("Any", value).index(":")
        except ValueError:
            raise ValueError("Words for a missing colon") from None
        return value


class _GuardsABuiltSpec(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        code = ord(value[:1] or " ")
        try:
            return f"{code:{value}}"
        except ValueError:
            raise ValueError("Words for a bad format") from None


type _GhostAlias = _NotDefinedAnywhere  # noqa: F821  # pyright: ignore[reportUndefinedVariable]  # a TYPE_CHECKING-only name


def _takes_a_ghost(thing: _GhostAlias) -> None:
    if thing.anything:
        return


class _ReadsAGhostHint(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _takes_a_ghost(cast("Any", None))
        return self


class _UnrelatedChecker:
    def check(self, value: str) -> None:
        raise ValueError("Words from an unrelated check")


class _CallsATypedCheckOnly(BaseModel):
    """`check` on a typed value reads its class and subclasses, never _UnrelatedChecker's."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _ = _UnrelatedChecker
        _find_base().check(value)
        return value


class _ReadsAClassLevelDescriptor(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _ = _WithADescriptor.loud
        return self


class _LoudIterable:
    def __iter__(self) -> Iterator[str]:
        raise ValueError("Words from __iter__")


def _find_iterable():  # noqa: ANN202  # no hint on purpose
    return _LoudIterable()


class _EnumeratesAnAppIterable(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        enumerate(_find_iterable())
        return self


class _ZipsAnAppIterable(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        zip(_find_iterable(), "ab")  # noqa: B905  # strict=True raises ValueError
        return self


class _LoudParent:
    @property
    def loud(self) -> str:
        raise ValueError("Words from an inherited property")


class _QuietChild(_LoudParent):
    pass


def _find_child():  # noqa: ANN202  # no hint on purpose
    return _QuietChild()


class _GetsAnInheritedProperty(BaseModel):
    x: str = ""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        getattr(_find_child(), self.x)
        return self


def _app_check(word: str) -> None:
    raise ValueError("Words from a partial's function")


_PART = functools.partial(_app_check, "x")


class _CallsAPartial(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _PART()
        return self


class _AssertingComputed(BaseModel):
    @computed_field
    @property
    def checked(self) -> int:
        raise AssertionError("Words from an asserting computed field")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        try:
            self.model_dump()
        except ValueError:
            pass
        return self


def _app_key(value: str) -> str:
    assert value, "Words from a sort key"
    return value


class _SortsWithAnAppKey(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_app_key)
        except ValueError:
            return value


class _ShiftsByAField(BaseModel):
    when: date | None = None
    step: timedelta = timedelta(days=1)

    @model_validator(mode="after")
    def _rule(self) -> Self:
        if self.when is not None:
            _ = self.when + self.step
        return self


class _PartialMeta(type):
    __call__ = functools.partialmethod(type.__call__)  # pyright: ignore[reportAssignmentType]  # the shape under test


class _PartialMetaBuilt(metaclass=_PartialMeta):
    pass


class _TypeCallMeta(type):
    __call__ = type.__call__


class _TypeCallMetaBuilt(metaclass=_TypeCallMeta):
    pass


class _BuildsWithAPartialMetaclass(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _PartialMetaBuilt()
        return self


class _BuildsWithTypeCall(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _TypeCallMetaBuilt()
        return self


_FIX2_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    ("split with sep=", _SplitsBySepKeyword, ".split"),
    ("split on input with a max", _SplitsByInputWithAMax, ".split"),
    ("split on an empty bytes", _SplitsOnAnEmptyBytes, ".split"),
    ("split on a literal with a max (R-10)", _SplitsQuietly, []),
    ("zip of a starred input", _ZipsAStarredInput, "builtins.zip"),
    (
        "a module instance's property",
        _ReadsAModuleInstanceProperty,
        ["Words from a module instance's property"],
    ),
    (
        "a computed field read in a validator",
        _ReadsAComputedField,
        ["Words from a computed field read in a validator"],
    ),
    ("a descriptor whose __get__ is a library one", _ReadsALibraryGet, "__get__ can't be read"),
    (
        "getattr with a literal and a default",
        _GetsOneProperty,
        ["Words from the named property", "Words from another property"],
    ),
    (
        "getattr over a table with a non-str name",
        _GetsMixedTableNames,
        ["Words from the named property", "Words from another property"],
    ),
    (
        "getattr with a module-level name (R-3)",
        _GetsAModuleNamedProperty,
        ["Words from the named property", "Words from another property"],
    ),
    (
        "getattr with a built name, typed __getattr__",
        _GetsFromATypedDynamic,
        ["Words from a typed __getattr__"],
    ),
    (
        "getattr with a built name, untyped __getattr__",
        _GetsFromAnUntypedDynamic,
        ["Words from __getattr__"],
    ),
    ("a fixed date shifted by input", _ShiftsAFixedDateByInput, "date arithmetic"),
    ("a fixed date shifted by a fixed product", _ShiftsAFixedDateByAFixedProduct, []),
    ("model_dump on a model that holds itself", _Tree, []),
    (
        "library methods under a ValueError guard",
        _GuardsALibraryMethod,
        ["Words for a missing colon"],
    ),
    ("a built spec under a ValueError guard", _GuardsABuiltSpec, ["Words for a bad format"]),
    ("a hint naming a TYPE_CHECKING-only class", _ReadsAGhostHint, []),
    (
        "a typed method reads only its own classes",
        _CallsATypedCheckOnly,
        ["Words from an override"],
    ),
    ("a class-level app descriptor", _ReadsAClassLevelDescriptor, ["Words from a descriptor"]),
    ("enumerate of an app iterable", _EnumeratesAnAppIterable, ["Words from __iter__"]),
    ("zip of an app iterable", _ZipsAnAppIterable, ["Words from __iter__"]),
    (
        "getattr with a built name reaches inherited properties",
        _GetsAnInheritedProperty,
        ["Words from an inherited property"],
    ),
    ("a partial of app code (R-4)", _CallsAPartial, ["Words from a partial's function"]),
    (
        "an asserting computed field under a guard (R-5)",
        _AssertingComputed,
        "has a serializer of its own",
    ),
    ("an app sort key under a guard (R-5)", _SortsWithAnAppKey, ["Words from a sort key"]),
    ("a timedelta field (R-6)", _ShiftsByAField, "date arithmetic"),
    (
        "a metaclass __call__ that isn't readable (R-7)",
        _BuildsWithAPartialMetaclass,
        "_PartialMeta.__call__",
    ),
    ("a metaclass __call__ that's type's own (R-7)", _BuildsWithTypeCall, []),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _FIX2_ROWS],
)
def test_each_fix_round_two_rule_holds(model: type[BaseModel], expected: list[str] | str) -> None:
    _assert_texts(_texts_of(model), expected)


class _SplitsThreeWays(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return cast("Any", value).split(":", 1, 2)[0]


class _UnshiftsByADateSpan(BaseModel):
    """`date - (date - date)` is date arithmetic too: the inner difference is a timedelta."""

    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        return None if value is None else date(2026, 1, 1) - (value - date(2020, 1, 1))


_ONLY_LOUD = ("loud",)
_ONLY_OTHER = ("other",)


class _GetsANameBoundTwice(BaseModel):
    """A name two loops bind can't be pinned to one table: any property could run."""

    @property
    def loud(self) -> str:
        raise ValueError("Words from the named property")

    @property
    def other(self) -> str:
        raise ValueError("Words from another property")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        for name in _ONLY_LOUD:
            pass
        for name in _ONLY_OTHER:  # noqa: B007  # the second binding is the point
            pass
        getattr(self, name)  # pyright: ignore[reportPossiblyUnboundVariable]  # the shape under test
        return self


class _SortsWithAMethodKey(BaseModel):
    x: list[str] = []

    def _key(self, value: str) -> str:
        assert value, "Words from a method used as a sort key"
        return value

    @model_validator(mode="after")
    def _rule(self) -> Self:
        try:
            sorted(self.x, key=self._key)
        except ValueError:
            pass
        return self


_FIX2_MORE_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    ("split with three arguments", _SplitsThreeWays, ".split"),
    ("a date less a date span", _UnshiftsByADateSpan, "date arithmetic"),
    (
        "getattr with a name bound twice",
        _GetsANameBoundTwice,
        ["Words from the named property", "Words from another property"],
    ),
    (
        "an app method used as a callback",
        _SortsWithAMethodKey,
        ["Words from a method used as a sort key"],
    ),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _FIX2_MORE_ROWS],
)
def test_each_last_fix_round_two_rule_holds(
    model: type[BaseModel], expected: list[str] | str
) -> None:
    _assert_texts(_texts_of(model), expected)


# Fix round 3 probes: partials wherever app code is read, and a date shifted by
# a value the sweep can't type.


def _asserting_key(prefix: str, value: str) -> str:
    assert value, "Words from a partial sort key"
    return prefix + value


_PARTIAL_KEY = functools.partial(_asserting_key, "x")
_INT_PARTIAL = functools.partial(int, base=10)


class _SortsWithAnInlinePartialKey(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=functools.partial(_asserting_key, "x"))
        except ValueError:
            return value


class _SortsWithAModulePartialKey(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_PARTIAL_KEY)
        except ValueError:
            return value


class _CallsALibraryPartialOnInput(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return str(_INT_PARTIAL(value))


def _untyped_step():  # noqa: ANN202  # no hint on purpose: the sweep can't type what it returns
    return timedelta(days=1)


class _ShiftsByAnUntypedValue(BaseModel):
    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        step = _untyped_step()
        return None if value is None else value + step


class _SubtractsTwoDates(BaseModel):
    """One date less another is a span, which can't overflow: quiet."""

    start: date | None = None
    end: date | None = None

    @model_validator(mode="after")
    def _rule(self) -> Self:
        if self.start is not None and self.end is not None and (self.end - self.start).days < 0:
            raise ValueError("Words for an end before the start")
        return self


def _quiet_two(prefix: str, value: str) -> str:
    return prefix + value


class _BuildsAPartial(BaseModel):
    """Building a partial runs nothing; what it wraps is read where it's used."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        functools.partial(_quiet_two, value)
        return value


class _GuardsALibraryPartial(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            return str(_INT_PARTIAL(value))
        except ValueError:
            raise ValueError("Words for a number that isn't one") from None


class _ShiftsAnUntypedValueByADate(BaseModel):
    """The date on the right, the untyped value on the left."""

    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        step = _untyped_step()
        return None if value is None else step + value


class _ShiftsAnUntypedValueByAProduct(BaseModel):
    """Neither side typed as a date: the product of a timedelta makes it date arithmetic."""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        start = _untyped_step()
        _ = start + timedelta(days=1) * 2
        return self


class _ShiftsAnUntypedValueByAnAssignedProduct(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        start = _untyped_step()
        delta = timedelta(days=1) * 2
        _ = start + delta
        return self


class _ShiftsAnUntypedValueByADateSpan(BaseModel):
    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        start = _untyped_step()
        _ = None if value is None else start + (value - date(2020, 1, 1))
        return value


_FIX3_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    ("building a partial", _BuildsAPartial, []),
    (
        "a library partial under a ValueError guard",
        _GuardsALibraryPartial,
        ["Words for a number that isn't one"],
    ),
    ("an untyped value plus a date", _ShiftsAnUntypedValueByADate, "date arithmetic"),
    (
        "an untyped value plus a timedelta product",
        _ShiftsAnUntypedValueByAProduct,
        "date arithmetic",
    ),
    (
        "an untyped value plus an assigned product",
        _ShiftsAnUntypedValueByAnAssignedProduct,
        "date arithmetic",
    ),
    ("an untyped value plus a date span", _ShiftsAnUntypedValueByADateSpan, "date arithmetic"),
    (
        "an inline partial sort key under a guard",
        _SortsWithAnInlinePartialKey,
        ["Words from a partial sort key"],
    ),
    (
        "a module-level partial sort key under a guard",
        _SortsWithAModulePartialKey,
        ["Words from a partial sort key"],
    ),
    ("a library partial called with input", _CallsALibraryPartialOnInput, "builtins.int"),
    ("a date shifted by an untyped value", _ShiftsByAnUntypedValue, "date arithmetic"),
    ("one date less another", _SubtractsTwoDates, ["Words for an end before the start"]),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _FIX3_ROWS],
)
def test_each_fix_round_three_rule_holds(model: type[BaseModel], expected: list[str] | str) -> None:
    _assert_texts(_texts_of(model), expected)


# Fix round 4 probes: a called library partial is judged with what it was built
# with, and a date span with one fixed operand the sweep can't type.

_ZIP_STRICT = functools.partial(zip, strict=True)
_ZIP_LOOSE = functools.partial(zip)
_DECODE = functools.partial(str, encoding="utf-8")
_ENUMERATE = functools.partial(enumerate)


def _bound_key(value: str) -> str:
    assert value, "Words from a bound callback"
    return value


_SORT = functools.partial(sorted, key=_bound_key)


class _ZipsWithABoundStrict(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        return [str(pair) for pair in _ZIP_STRICT(value, value)]


class _ZipsWithAPlainPartial(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        return [str(pair) for pair in _ZIP_LOOSE(value, value)]


class _DecodesWithABoundEncoding(BaseModel):
    x: bytes = b""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: bytes) -> bytes:
        _DECODE(value)
        return value


class _SortsWithABoundCallback(BaseModel):
    """Fable's Q1: a library partial with app code bound in, under a guard."""

    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return _SORT(value)
        except ValueError:
            return value


class _EnumeratesThroughAPartial(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _ENUMERATE(_find_iterable())
        return self


_FAR_DAY = date(9999, 12, 30)


def _unhinted_day():  # noqa: ANN202  # no hint on purpose: the sweep can't type what it returns
    return date(2020, 1, 1)


class _ShiftsByAFixedSpanWithAnUntypedSide(BaseModel):
    """Fable's Q2: `when + (_FAR_DAY - _unhinted_day())`, both span operands fixed."""

    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        when = cast("Any", value)
        return when + (_FAR_DAY - _unhinted_day())


class _ShiftsByAFixedDatePlusAnUntypedValue(BaseModel):
    """`when + (_FAR_DAY + _untyped_step())`: the inner sum is a date."""

    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        when = cast("Any", value)
        return when + (_FAR_DAY + _untyped_step())


class _SortsWithABoundCallbackAsAKey(BaseModel):
    """A partial with app code bound in, handed on as a callback."""

    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_SORT)
        except ValueError:
            return value


class _IndexTwo:
    """Not a literal, so a partial bound to it can't count as fixed."""

    def __index__(self) -> int:
        return 2


_DECIMAL_TWO = Decimal(2)
_INT_BASE = functools.partial(int, base=_IndexTwo())
_INT_FROM_OBJECT = functools.partial(int, _DECIMAL_TWO)
_NORMALIZE = functools.partial(unicodedata.normalize, "NFKD")


class _OverridesABoundKeywordWithALiteral(BaseModel):
    """The call's literal keyword replaces the bound one, so the call is fixed."""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        _INT_BASE("10", base=2)
        return self


class _CallsAPartialBoundToAnObject(BaseModel):
    """A bound value that isn't a literal can't make the call fixed."""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        _INT_FROM_OBJECT()
        return self


class _NormalizesThroughABoundForm(BaseModel):
    """The bound literal form goes first, so it's the literal form normalize needs."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return _NORMALIZE(value)


class _ScaledDate(date):
    """An app date with an operator of its own, read as a dunder."""

    def __mul__(self, times: object) -> _ScaledDate:
        return self


_SCALED = _ScaledDate(2026, 1, 1)


class _ShiftsByAnAppDateProduct(BaseModel):
    """`when + (_SCALED * step)`: an app date's operator hands back a date."""

    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        when = cast("Any", value)
        step = _untyped_step()
        return when + (_SCALED * step)


class _ScalesAnAppDate(BaseModel):
    """`_SCALED * step` alone runs the app's __mul__, which is read: nothing to refuse."""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        step = _untyped_step()
        _ = _SCALED * step
        return self


_FIX4_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    ("an app date's product, added on", _ShiftsByAnAppDateProduct, "date arithmetic"),
    ("an app date's product alone", _ScalesAnAppDate, []),
    (
        "a fixed date plus an untyped value, added on",
        _ShiftsByAFixedDatePlusAnUntypedValue,
        "date arithmetic",
    ),
    (
        "a bound callback handed on as a key",
        _SortsWithABoundCallbackAsAKey,
        ["Words from a bound callback"],
    ),
    ("a bound keyword overridden by a literal", _OverridesABoundKeywordWithALiteral, []),
    ("a bound value that isn't a literal", _CallsAPartialBoundToAnObject, "builtins.int"),
    ("a bound positional goes first", _NormalizesThroughABoundForm, []),
    ("a partial of zip with strict bound in", _ZipsWithABoundStrict, "builtins.zip"),
    ("a partial of zip with nothing bound", _ZipsWithAPlainPartial, []),
    ("a partial of str with an encoding bound in", _DecodesWithABoundEncoding, "builtins.str"),
    (
        "a library partial with an app callback bound in",
        _SortsWithABoundCallback,
        ["Words from a bound callback"],
    ),
    ("a library partial's dunders", _EnumeratesThroughAPartial, ["Words from __iter__"]),
    ("a fixed span with an untyped side", _ShiftsByAFixedSpanWithAnUntypedSide, "date arithmetic"),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _FIX4_ROWS],
)
def test_each_fix_round_four_rule_holds(model: type[BaseModel], expected: list[str] | str) -> None:
    _assert_texts(_texts_of(model), expected)


# Fix round 5 probes: an app callable object wherever a callback is, a bound
# value keeping its class, an after validator's value typed by its field, and
# the three sub-rules the round 17a fix 4 re-review found unpinned.


class _CallableKey:
    def __call__(self, value: str) -> str:
        assert value, "Words from a callable key"
        return value


_CALLABLE_KEY = _CallableKey()
_SORT_BY_CALLABLE = functools.partial(sorted, key=_CALLABLE_KEY)
_SORT_BY_BUILT_CALLABLE = functools.partial(sorted, key=_CallableKey())


class _SortsWithACallableKey(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_CALLABLE_KEY)
        except ValueError:
            return value


class _SortsWithAKeyBuiltInPlace(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_CallableKey())
        except ValueError:
            return value


class _SortsWithABoundCallableKey(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return _SORT_BY_CALLABLE(value)
        except ValueError:
            return value


class _SortsWithABoundBuiltCallableKey(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return _SORT_BY_BUILT_CALLABLE(value)
        except ValueError:
            return value


class _BadString:
    def __str__(self) -> str:
        raise ValueError("Words from a bound value's __str__")


_STR_OF_BAD = functools.partial(str, _BadString())


class _StringifiesABoundValue(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _STR_OF_BAD()
        return self


def _span_unhinted():  # noqa: ANN202  # no hint on purpose: the sweep can't type what it returns
    return timedelta(days=5)


class _ShiftsAnUnannotatedValue(BaseModel):
    """Fable's S6 in after mode: the value is the field's date by then."""

    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return None if value is None else value + _span_unhinted()


class _ShiftsTwoFieldsUnannotated(BaseModel):
    """One validator for two fields: the value is either field's type."""

    when: date | None = None
    label: str = ""

    @field_validator("when", "label")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value if not value else value + _span_unhinted()


class _ShiftsTwoFieldsDateSecond(BaseModel):
    """The same, with the date field named second."""

    label: str = ""
    when: date | None = None

    @field_validator("label", "when")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value if not value else value + _span_unhinted()


class _ShiftsARawValue(BaseModel):
    """In before mode the value is raw input, so it stays untyped: not refused."""

    x: date | None = None

    @field_validator("x", mode="before")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value if not value else value + _span_unhinted()


class _ShiftsBySpanWithADateOnTheRight(BaseModel):
    """`when + (_untyped_step() + _FAR_DAY)`: the date is on the right of the inner sum."""

    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: date | None) -> date | None:
        when = cast("Any", value)
        return when + (_untyped_step() + _FAR_DAY)


def _asserting_mapper(value: str) -> str:
    assert value, "Words from a positionally bound function"
    return value


_MAP_BOUND = functools.partial(map, _asserting_mapper)
_SORT_BY_NESTED = functools.partial(sorted, key=functools.partial(_asserting_key, "x"))


class _MapsWithAPositionallyBoundFunction(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return list(_MAP_BOUND(value))
        except ValueError:
            return value


class _SortsWithANestedPartialKey(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return _SORT_BY_NESTED(value)
        except ValueError:
            return value


class _ShiftsAnAnnotatedObjectValue(BaseModel):
    """An annotated value keeps its annotation: `object` stays untyped, so an
    untyped sum stays out (both sides can't be typed)."""

    x: date | None = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: object) -> object:
        return value if not value else value + _span_unhinted()  # pyright: ignore[reportOperatorIssue]  # the shape under test


_FIX5_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    ("an annotated value keeps its annotation", _ShiftsAnAnnotatedObjectValue, []),
    ("a callable object as a key", _SortsWithACallableKey, ["Words from a callable key"]),
    (
        "a callable object built in place as a key",
        _SortsWithAKeyBuiltInPlace,
        ["Words from a callable key"],
    ),
    (
        "a callable object bound into a partial",
        _SortsWithABoundCallableKey,
        ["Words from a callable key"],
    ),
    (
        "a callable object built into a partial",
        _SortsWithABoundBuiltCallableKey,
        ["Words from a callable key"],
    ),
    ("a bound value's dunder", _StringifiesABoundValue, ["Words from a bound value's __str__"]),
    ("an unannotated after-mode value", _ShiftsAnUnannotatedValue, "date arithmetic"),
    ("an unannotated value for two fields", _ShiftsTwoFieldsUnannotated, "date arithmetic"),
    (
        "an unannotated value for two fields, date second",
        _ShiftsTwoFieldsDateSecond,
        "date arithmetic",
    ),
    ("an unannotated before-mode value", _ShiftsARawValue, []),
    ("a span with the date on the right", _ShiftsBySpanWithADateOnTheRight, "date arithmetic"),
    (
        "app code bound positionally",
        _MapsWithAPositionallyBoundFunction,
        ["Words from a positionally bound function"],
    ),
    (
        "a partial bound into a partial",
        _SortsWithANestedPartialKey,
        ["Words from a partial sort key"],
    ),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _FIX5_ROWS],
)
def test_each_fix_round_five_rule_holds(model: type[BaseModel], expected: list[str] | str) -> None:
    _assert_texts(_texts_of(model), expected)


# Fix 6, ruling 1: one resolver for every callable target. The matrix runs each
# path a callable reaches the walker by against each kind of callable, under a
# ValueError `try`, and every path has to read a kind the same way.


def _m_function(value: object) -> object:
    assert value, "Words from a matrix function"
    return value


@functools.cache
def _m_cached(value: object) -> object:
    assert value, "Words from a matrix cached function"
    return value


class _MCallable:
    def __call__(self, value: object) -> object:
        assert value, "Words from a matrix callable object"
        return value


class _MLibraryCall(contextlib.ContextDecorator):
    """Its `__call__` is contextlib's, which calls back into methods the sweep can't see."""


class _MBase:
    def __call__(self, value: object) -> object:
        return self.check(value)

    def check(self, value: object) -> object:
        return value


class _MChild(_MBase):
    def check(self, value: object) -> object:
        assert value, "Words from a matrix child's check"
        return value


class _MOwnCallPartial(functools.partial[object]):
    def __call__(self, /, *args: object, **keywords: object) -> object:
        assert args, "Words from a matrix partial's own call"
        return args


class _MObject:
    def method(self, value: object) -> object:
        return self.check(value)

    def check(self, value: object) -> object:
        assert value, "Words from a matrix object's own check"
        return value

    @classmethod
    def class_rule(cls, value: object) -> object:
        return cls.check_class(value)

    @classmethod
    def check_class(cls, value: object) -> object:
        assert value, "Words from a matrix class's own check"
        return value


class _MBuilt:
    def __init__(self, value: object) -> None:
        assert value, "Words from a matrix constructor"


class _MKind(enum.Enum):
    A = "a"


def _m_decorator(func: Callable[[object], object]) -> Callable[[object], object]:
    def wrapper(value: object) -> object:
        return func(value)

    return wrapper


@_m_decorator
def _m_decorated(value: object) -> object:
    return value


class _MOwner:
    """What a matrix probe sits on. Its harmless `check` and `check_class` mean a
    target read with the wrong class as `self` misses the target's own."""

    def check(self, value: object) -> object:
        return value

    @classmethod
    def check_class(cls, value: object) -> object:
        return value


_M_OBJECT = _MObject()

#: Each kind of callable, and what every path has to read from it.
_MATRIX_KINDS: dict[str, tuple[object, list[str]]] = {
    "app function": (_m_function, ["Words from a matrix function"]),
    "cached app function": (_m_cached, ["Words from a matrix cached function"]),
    "app callable object": (_MCallable(), ["Words from a matrix callable object"]),
    "library __call__": (_MLibraryCall(), ["<refused: ContextDecorator.__call__ can't be read>"]),
    "inherited app __call__": (_MChild(), ["Words from a matrix child's check"]),
    "partial of an app function": (
        functools.partial(_m_function),
        ["Words from a matrix function"],
    ),
    "partial of an app object": (
        functools.partial(_MCallable()),
        ["Words from a matrix callable object"],
    ),
    "partial with its own __call__": (
        _MOwnCallPartial(_m_function),
        ["Words from a matrix function", "Words from a matrix partial's own call"],
    ),
    "bound method": (_M_OBJECT.method, ["Words from a matrix object's own check"]),
    "classmethod through its class": (
        _MObject.class_rule,
        ["Words from a matrix class's own check"],
    ),
    "app class": (_MBuilt, ["Words from a matrix constructor"]),
    "app enum": (_MKind, []),
    "library class": (int, []),
    "library function": (json.loads, []),
    "library partial": (functools.partial(int, base=16), []),
    "behind another decorator": (
        _m_decorated,
        ["<unreadable call to func, which isn't a module name>"],
    ),
}

# Stand-ins: each matrix run swaps in the kind under test.
_TARGET: Any = None
_TARGET_PARTIAL: Any = None
_BOUND_KEY: Any = None
_BOUND_MAP: Any = None
_TABLE: dict[str, Any] = {}
_MHolder: Any = None
_M_HOLDER: Any = None
_M_BAG: Any = None


class _MBag:
    """An object that keeps the target in its own `__dict__`."""


def _mp_direct(cls: Any, value: Any) -> object:
    try:
        return _TARGET(value)
    except ValueError:
        return value


def _mp_through_a_class(cls: Any, value: Any) -> object:
    try:
        return _MHolder.TARGET(value)
    except ValueError:
        return value


def _mp_through_cls(cls: Any, value: Any) -> object:
    try:
        return cls.TARGET(value)
    except ValueError:
        return value


def _mp_on_an_object(cls: Any, value: Any) -> object:
    try:
        return _M_HOLDER.TARGET(value)
    except ValueError:
        return value


def _mp_in_an_objects_dict(cls: Any, value: Any) -> object:
    try:
        return _M_BAG.TARGET(value)
    except ValueError:
        return value


def _mp_handed_on_from_an_objects_dict(cls: Any, value: Any) -> object:
    try:
        return sorted(value, key=_M_BAG.TARGET)
    except ValueError:
        return value


def _mp_partial_called(cls: Any, value: Any) -> object:
    try:
        return _TARGET_PARTIAL(value)
    except ValueError:
        return value


def _mp_bound_by_keyword(cls: Any, value: Any) -> object:
    try:
        return _BOUND_KEY(value)
    except ValueError:
        return value


def _mp_bound_by_position(cls: Any, value: Any) -> object:
    try:
        return list(_BOUND_MAP(value))
    except ValueError:
        return value


def _mp_handed_on_by_keyword(cls: Any, value: Any) -> object:
    try:
        return sorted(value, key=_TARGET)
    except ValueError:
        return value


def _mp_handed_on_by_position(cls: Any, value: Any) -> object:
    try:
        return list(map(_TARGET, value))
    except ValueError:
        return value


def _mp_table_entry_called(cls: Any, value: Any) -> object:
    try:
        return _TABLE["a"](value)
    except ValueError:
        return value


def _mp_table_entry_handed_on(cls: Any, value: Any) -> object:
    try:
        return sorted(value, key=_TABLE["a"])
    except ValueError:
        return value


def _mp_handed_on_through_cls(cls: Any, value: Any) -> object:
    try:
        return sorted(value, key=cls.TARGET)
    except ValueError:
        return value


def _mp_handed_on_through_a_class(cls: Any, value: Any) -> object:
    try:
        return sorted(value, key=_MHolder.TARGET)
    except ValueError:
        return value


_MATRIX_PATHS: dict[str, Callable[..., object]] = {
    "a direct call": _mp_direct,
    "a call through a class": _mp_through_a_class,
    "a call through cls": _mp_through_cls,
    "a method on a module-level object": _mp_on_an_object,
    "in an object's own dict": _mp_in_an_objects_dict,
    "handed on from an object's own dict": _mp_handed_on_from_an_objects_dict,
    "a partial, called": _mp_partial_called,
    "bound into a partial by keyword": _mp_bound_by_keyword,
    "bound into a partial by position": _mp_bound_by_position,
    "handed on by keyword": _mp_handed_on_by_keyword,
    "handed on by position": _mp_handed_on_by_position,
    "a table entry, called": _mp_table_entry_called,
    "a table entry, handed on": _mp_table_entry_handed_on,
    "handed on through cls": _mp_handed_on_through_cls,
    "handed on through a class": _mp_handed_on_through_a_class,
}


def _matrix_reason(text: str) -> str:
    """A refusal without the code it quotes, so each path's reads compare."""
    found = re.fullmatch(r"<unreadable.* in [^ ]+: (.+)>", text)
    return f"<refused: {found.group(1)}>" if found else text


def _matrix_texts(template: Callable[..., object], target: object) -> list[str]:
    """What a path template reads with `target` in every slot it uses."""
    holder = type("_MatrixHolder", (_MOwner,), {"TARGET": target, "__module__": __name__})
    called = cast("Callable[..., Any]", target)
    names = {
        **template.__globals__,
        "_TARGET": target,
        "_TARGET_PARTIAL": functools.partial(called),
        "_BOUND_KEY": functools.partial(sorted, key=called),
        "_BOUND_MAP": functools.partial(map, called),
        "_TABLE": {"a": target},
        "_MHolder": holder,
        "_M_HOLDER": holder(),
    }
    bag = _MBag()
    vars(bag)["TARGET"] = target
    names["_M_BAG"] = bag
    func = types.FunctionType(template.__code__, names, template.__name__)
    ctx = _Context({holder})
    texts = [*_raised_texts(func, holder, ctx), *ctx.settle()]
    return sorted({_matrix_reason(text) for text in texts})


#: Python flattens a partial of a partial, even an app subclass with a `__call__` of
#: its own, so only what that wraps runs.
_MATRIX_FLATTENED = {
    ("a partial, called", "partial with its own __call__"): ["Words from a matrix function"],
}


@pytest.mark.parametrize("kind", list(_MATRIX_KINDS))
@pytest.mark.parametrize("path", list(_MATRIX_PATHS))
def test_every_path_reads_every_kind_of_callable_the_same_way(path: str, kind: str) -> None:
    target, expected = _MATRIX_KINDS[kind]
    expected = _MATRIX_FLATTENED.get((path, kind), expected)
    assert _matrix_texts(_MATRIX_PATHS[path], target) == sorted(expected)


def _mpu_direct(cls: Any, value: Any) -> object:
    return _TARGET(value)


def _mpu_through_a_class(cls: Any, value: Any) -> object:
    return _MHolder.TARGET(value)


def _mpu_through_cls(cls: Any, value: Any) -> object:
    return cls.TARGET(value)


def _mpu_on_an_object(cls: Any, value: Any) -> object:
    return _M_HOLDER.TARGET(value)


def _mpu_in_an_objects_dict(cls: Any, value: Any) -> object:
    return _M_BAG.TARGET(value)


def _mpu_partial_called(cls: Any, value: Any) -> object:
    return _TARGET_PARTIAL(value)


def _mpu_table_entry_called(cls: Any, value: Any) -> object:
    return _TABLE["a"](value)


@pytest.mark.parametrize(
    "kind", ["app enum", "library class", "library function", "library partial"]
)
@pytest.mark.parametrize(
    "template",
    [
        _mpu_direct,
        _mpu_through_a_class,
        _mpu_through_cls,
        _mpu_on_an_object,
        _mpu_in_an_objects_dict,
        _mpu_partial_called,
        _mpu_table_entry_called,
    ],
)
def test_every_direct_path_judges_library_words(template: Callable[..., object], kind: str) -> None:
    """Without a ValueError `try`, library code called on any path is judged."""
    texts = _matrix_texts(template, _MATRIX_KINDS[kind][0])
    assert any("can raise its own message" in text for text in texts), texts


# Fix 6 probes as models: Codex's R2-M9, an object built in place and called, the
# quiet receivers that call what they're handed, and the after-mode value hint.

_PARTIAL_OF_KEY = functools.partial(_CallableKey())


class _CallsAPartialOfACallableObject(BaseModel):
    """Codex's R2-M9: `partial(Key())()` under a ValueError `try`."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            return _PARTIAL_OF_KEY(value)
        except ValueError:
            return value


class _CallsAnObjectBuiltInPlace(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            return _CallableKey()(value)
        except ValueError:
            return value


_RAISE_BOUND = functools.partial(ValueError, "Words bound into an error")


class _RaisesAnErrorBoundInAPartial(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        raise _RAISE_BOUND()


_INT_OF = functools.partial(int, "12")


class _IteratesALibraryCallable(BaseModel):
    """`iter(f, sentinel)` calls `f`: a library one is judged, not let through."""

    x: list[int] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[int]) -> list[int]:
        return [*value, *iter(_INT_OF, 12)]


class _IteratesOneValue(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        return [next(iter(value), "")]


_LIBRARY_REPLACEMENT = operator.methodcaller("group", 0)
_PLAIN_DIGITS = re.compile(r"\d")


def _app_replacement(found: re.Match[str]) -> str:
    assert found, "Words from an app replacement"
    return "#"


class _SubstitutesWithALibraryCallable(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return re.sub(r"\d", _LIBRARY_REPLACEMENT, value)


class _SubstitutesWithALiteral(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return _PLAIN_DIGITS.sub("#", re.sub(r"\s", " ", value))


class _SubstitutesWithAppCode(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return _PLAIN_DIGITS.sub(_app_replacement, value)


class _ShiftsEveryFieldStar(BaseModel):
    """Fable's U2StarFields: `"*"` types the value as any field."""

    x: date | None = None

    @field_validator("*")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value else value


class _ShiftsStarAndAName(BaseModel):
    label: str = ""
    when: date | None = None

    @field_validator("*", "label")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value else value


class _ShiftsAKnownAndAnUnknownField(BaseModel):
    """A name the model doesn't have adds nothing; the known date still types it."""

    when: date | None = None

    @field_validator("when", "gone", check_fields=False)
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value else value


class _ShiftsOnlyAnUnknownField(BaseModel):
    """Only a name the model doesn't have: nothing types the value."""

    when: date | None = None

    @field_validator("gone", check_fields=False)
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value else value


class _ShiftsWithAnInfoParameter(BaseModel):
    when: date | None = None

    @field_validator("when")
    @classmethod
    def _rule(cls, value, info: ValidationInfo):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value and info else value


def _shift_unannotated(value):  # noqa: ANN001, ANN202  # unannotated on purpose
    return value + _span_unhinted() if value else value


def _shift_item_unannotated(value):  # noqa: ANN001, ANN202  # unannotated on purpose
    return value + _span_unhinted() if value else value


class _ShiftsInAnAnnotatedAfterValidator(BaseModel):
    when: Annotated[date | None, AfterValidator(_shift_unannotated)] = None


class _ShiftsInANestedAfterValidator(BaseModel):
    """The validator sits on each item, so the item's type types it."""

    days: list[Annotated[date, AfterValidator(_shift_item_unannotated)]] = []


def _shift_raw_unannotated(value):  # noqa: ANN001, ANN202  # unannotated on purpose
    return value + _span_unhinted() if value else value


class _ShiftsInAnAnnotatedBeforeValidator(BaseModel):
    when: Annotated[date | None, BeforeValidator(_shift_raw_unannotated)] = None


class _SubstitutesWithAKeywordLiteral(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return re.sub(r"\d", repl="#", string=value)


_PLAIN_REPLACEMENT = "#"


class _SubstitutesWithAShadowedReplacement(BaseModel):
    """A local hides the module's string: what it holds is the request's."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _PLAIN_REPLACEMENT = cast("Any", value)  # noqa: N806  # shadows on purpose
        return re.sub(r"\d", _PLAIN_REPLACEMENT, value)


class _CallableReplacement:
    def __call__(self, found: re.Match[str]) -> str:
        assert found, "Words from a callable replacement"
        return "#"


_CALLABLE_REPLACEMENT = _CallableReplacement()


class _SubstitutesWithACallableObject(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return _PLAIN_DIGITS.sub(_CALLABLE_REPLACEMENT, value)


class _MOtherChild(_MBase):
    def check(self, value: object) -> object:
        assert value, "Words from another matrix child's check"
        return value


_M_CHILD = _MChild()
_M_OTHER_CHILD = _MOtherChild()


class _CallsTwoChildrenOfOneBase(BaseModel):
    """One `__call__` read for two classes: each one's own `check` is read."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _M_CHILD(value)
        _M_OTHER_CHILD(value)
        return value


class _AssertingGetBase:
    def __get__(self, instance: object, owner: type | None = None) -> object:
        assert instance, "Words from an inherited __get__"
        return self


class _InheritsAnAppGet(_AssertingGetBase):
    pass


class _ReadsAnInheritedDescriptor(BaseModel):
    _picker: ClassVar[_InheritsAnAppGet] = _InheritsAnAppGet()

    @model_validator(mode="after")
    def _rule(self) -> Self:
        if self._picker:
            return self
        return self


class _BuildsAnAppClassThroughAChain(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _THIS._MBuilt(self)
        return self


def _checks_through_self(self: Any, value: object) -> object:
    return self.check(value)


class _HoldsAPartial:
    """A partial on a class binds like a function (3.14+): its `self` is the object."""

    pick = functools.partial(_checks_through_self)

    def check(self, value: object) -> object:
        assert value, "Words from a partial holder's check"
        return value


_PARTIAL_HOLDER = _HoldsAPartial()


class _CallsAPartialOffAnObject(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            return cast("str", _PARTIAL_HOLDER.pick(value))  # pyright: ignore[reportCallIssue]  # it binds the holder (3.14+)
        except ValueError:
            return value


_A_BAD_STRING = _BadString()
_PREFIX = "a"


class _HandsOnDataBesideABadString(BaseModel):
    """A string handed to `len` is data, not something `len` calls."""

    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        held = _A_BAD_STRING
        return value if len(_PREFIX) and held else value


class _Sized:
    def __len__(self) -> int:
        raise AssertionError("Words from a __len__")


_SIZED = _Sized()
_SIZED_ITEMS = [_Sized()]


class _SizesAnAppObject(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        return value + len(_SIZED)


class _SortsByLength(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            sorted(_SIZED_ITEMS, key=len)  # nothing else here asks for __len__
        except ValueError:
            return value
        return value


class _DumpsThroughItsClass(BaseModel):
    x: int = 0

    @computed_field
    @property
    def doubled(self) -> int:
        raise ValueError("Words from a computed field")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        _DumpsThroughItsClass.model_dump(self)
        return self


class _BuildsErrorsInAMap(BaseModel):
    """An error class handed on is built by what it's handed to."""

    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            list(map(_BakedError, value))  # pyright: ignore[reportArgumentType]  # the shape under test
        except ValueError:
            return value
        return value


class _CallsADescriptorOffSelf(BaseModel):
    _picker: ClassVar[_InheritsAnAppGet] = _InheritsAnAppGet()

    @model_validator(mode="after")
    def _rule(self) -> Self:
        try:
            self._picker(self)  # pyright: ignore[reportCallIssue]  # the shape under test
        except ValueError:
            return self
        return self


class _CallsALibraryDescriptorOffSelf(BaseModel):
    x: int = 0

    @functools.singledispatchmethod
    def _pick(self, value: Any) -> Any:
        return value

    @model_validator(mode="after")
    def _rule(self) -> Self:
        try:
            self._pick(self.x)
        except ValueError:
            return self
        return self


class _CallsAPropertyOffItsClass(BaseModel):
    """Read off the class, a property is the property: calling it is a TypeError."""

    x: int = 0

    @property
    def loud(self) -> int:
        raise AssertionError("Words from a loud property")

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            cls.loud(value)  # pyright: ignore[reportCallIssue]  # the shape under test
        except ValueError:
            return value
        return value


class _CallsAPropertyOffSelf(BaseModel):
    x: int = 0

    @property
    def loud(self) -> Any:
        raise AssertionError("Words from a loud property")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        try:
            self.loud(self.x)
        except ValueError:
            return self
        return self


class _HasADescriptor:
    picker = _InheritsAnAppGet()


_DESCRIPTOR_HOLDER = _HasADescriptor()


class _CallsADescriptorOffAnObject(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            _DESCRIPTOR_HOLDER.picker(value)  # pyright: ignore[reportCallIssue]  # the shape under test
        except ValueError:
            return value
        return value


class _CopiesItselfWithLiterals(BaseModel):
    """Literals don't make a method on the input fixed: its receiver is the input."""

    x: int = 0

    @model_validator(mode="after")
    def _rule(self) -> Self:
        self.model_copy(deep=True)
        return self


class _CallsAClassMethodOffAnObject(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            return cast("str", _M_OBJECT.check_class(value))
        except ValueError:
            return value


class _KeyHolder:
    def pick(self, value: object) -> object:
        return self.check(value)

    def check(self, value: object) -> object:
        assert value, "Words from a key holder's check"
        return value


class _CallsAFunctionThroughItsClass(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            return cast("str", _KeyHolder.pick(cast("Any", value), value))
        except ValueError:
            return value


class _SortsByAFunctionThroughItsClass(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_KeyHolder.pick)  # pyright: ignore[reportArgumentType, reportCallIssue]  # the shape under test
        except ValueError:
            return value


class _PatternSubsWithALibraryCallable(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return _PLAIN_DIGITS.sub(_LIBRARY_REPLACEMENT, value)


class _SubstitutesWithAnFString(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        return re.sub(r"\d", f"{_PLAIN_REPLACEMENT}", value)


_FIX6_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    (
        "a partial read off an object",
        _CallsAPartialOffAnObject,
        ["Words from a partial holder's check"],
    ),
    ("data handed to a call", _HandsOnDataBesideABadString, []),
    ("len of an app object", _SizesAnAppObject, ["Words from a __len__"]),
    ("len handed on as a key", _SortsByLength, ["Words from a __len__"]),
    ("model_dump through its class", _DumpsThroughItsClass, "has a serializer of its own"),
    ("an error class handed on", _BuildsErrorsInAMap, ["Words baked into a class"]),
    (
        "a library descriptor called off self",
        _CallsALibraryDescriptorOffSelf,
        "singledispatchmethod descriptor",
    ),
    ("a property called off its class", _CallsAPropertyOffItsClass, []),
    ("literals on a method of the input", _CopiesItselfWithLiterals, ".model_copy"),
    (
        "a classmethod off an object",
        _CallsAClassMethodOffAnObject,
        ["Words from a matrix class's own check"],
    ),
    (
        "a function called through its class",
        _CallsAFunctionThroughItsClass,
        ["Words from a key holder's check"],
    ),
    (
        "a function handed on through its class",
        _SortsByAFunctionThroughItsClass,
        ["Words from a key holder's check"],
    ),
    ("Pattern.sub with a library replacement", _PatternSubsWithALibraryCallable, "re.Pattern.sub"),
    ("re.sub with an f-string", _SubstitutesWithAnFString, []),
    (
        "an app class built through a chain",
        _BuildsAnAppClassThroughAChain,
        ["Words from a matrix constructor"],
    ),
    ("a table entry, called on input", _CallsATableEntry, ["Words from a module helper"]),
    ("re.sub with a keyword literal", _SubstitutesWithAKeywordLiteral, []),
    ("re.sub with a shadowed replacement", _SubstitutesWithAShadowedReplacement, "re.sub"),
    (
        "Pattern.sub with a callable object",
        _SubstitutesWithACallableObject,
        ["Words from a callable replacement"],
    ),
    (
        "one __call__ read for two classes",
        _CallsTwoChildrenOfOneBase,
        ["Words from a matrix child's check", "Words from another matrix child's check"],
    ),
    ("an inherited app __get__", _ReadsAnInheritedDescriptor, ["Words from an inherited __get__"]),
    (
        "a partial of a callable object",
        _CallsAPartialOfACallableObject,
        ["Words from a callable key"],
    ),
    ("an object built in place, called", _CallsAnObjectBuiltInPlace, ["Words from a callable key"]),
    (
        "an error bound in a partial, raised",
        _RaisesAnErrorBoundInAPartial,
        ["Words bound into an error"],
    ),
    ("iter of a library callable", _IteratesALibraryCallable, "builtins.iter"),
    ("iter of one value", _IteratesOneValue, []),
    ("re.sub with a library replacement", _SubstitutesWithALibraryCallable, "re.sub"),
    ("re.sub and Pattern.sub with literals", _SubstitutesWithALiteral, []),
    ("Pattern.sub with app code", _SubstitutesWithAppCode, ["Words from an app replacement"]),
    ("a wildcard field validator", _ShiftsEveryFieldStar, "date arithmetic"),
    ("a wildcard and a name", _ShiftsStarAndAName, "date arithmetic"),
    ("a known and an unknown field", _ShiftsAKnownAndAnUnknownField, "date arithmetic"),
    ("only an unknown field", _ShiftsOnlyAnUnknownField, []),
    ("an info parameter", _ShiftsWithAnInfoParameter, "date arithmetic"),
    ("an Annotated after validator", _ShiftsInAnAnnotatedAfterValidator, "date arithmetic"),
    ("a nested Annotated after validator", _ShiftsInANestedAfterValidator, "date arithmetic"),
    ("an Annotated before validator", _ShiftsInAnAnnotatedBeforeValidator, []),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _FIX6_ROWS],
)
def test_each_fix_round_six_rule_holds(model: type[BaseModel], expected: list[str] | str) -> None:
    _assert_texts(_texts_of(model), expected)


@pytest.mark.parametrize(
    ("model", "words"),
    [
        pytest.param(_CallsADescriptorOffSelf, "Words from an inherited __get__", id="off self"),
        pytest.param(
            _CallsADescriptorOffAnObject, "Words from an inherited __get__", id="off an object"
        ),
        pytest.param(
            _CallsAPropertyOffSelf, "Words from a loud property", id="a property off self"
        ),
    ],
)
def test_a_call_through_a_descriptor_reads_it_and_refuses_what_it_hands_back(
    model: type[BaseModel], words: str
) -> None:
    """The read runs the app's `__get__` (or getter), so it's read; what comes back
    is called, and nothing says what that is."""
    texts = _texts_of(model)
    assert words in texts
    assert any("it calls what an attribute read hands back" in text for text in texts), texts


# Fix 7, ruling 2: a call is read by every app callable mentioned in it, at any depth
# (Fable's G-1 spellings), and a local by what binds it.


def _g1_key(value: str) -> str:
    assert value, "Words from a mentioned key"
    return value


class _G1Key:
    def __call__(self, value: str) -> str:
        assert value, "Words from a mentioned key"
        return value

    def check(self, value: str) -> str:
        assert value, "Words from a mentioned check"
        return value


_G1_KEY = _G1Key()
_G1_TABLE = {"a": _g1_key}


def _g1_helper(value: list[str], key: Callable[[str], str] = _g1_key) -> list[str]:
    try:
        return sorted(value, key=key)
    except ValueError:
        return value


def _make_g1_key() -> Callable[[str], str]:
    if not _G1_TABLE:
        raise ValueError("Words from a key maker")
    return _g1_key


class _G1KeywordSplat(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, **{"key": _g1_key})  # pyright: ignore[reportCallIssue, reportArgumentType]  # the shape under test
        except ValueError:
            return value


class _G1Starred(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return list(map(*(_g1_key, value)))
        except ValueError:
            return value


class _G1ConditionalCallback(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_g1_key if value else _G1_KEY)
        except ValueError:
            return value


class _G1ConditionalCallee(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            (_g1_key if value else _G1_KEY)(value[0])
        except ValueError:
            return value
        return value


class _G1Walrus(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            result = sorted(value, key=(key := _g1_key))
        except ValueError:
            return value
        del key
        return result


class _G1TableGetCalled(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            _G1_TABLE.get("a")(value[0])  # pyright: ignore[reportOptionalCall]  # the shape under test
        except ValueError:
            return value
        return value


class _G1TableGetHandedOn(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_G1_TABLE.get("a"))
        except ValueError:
            return value


class _G1LocalAlias(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            key = _g1_key
            return sorted(value, key=key)
        except ValueError:
            return value


class _G1UnpackedAlias(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            key, _other = _g1_key, 1
            return sorted(value, key=key)
        except ValueError:
            return value


class _G1ParameterDefault(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        return _g1_helper(value)


class _G1TypedLocalsMethod(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            holder = _G1_KEY
            return sorted(value, key=holder.check)
        except ValueError:
            return value


class _G1LoopOverATable(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            for key in _G1_TABLE.values():
                key(value[0])
        except ValueError:
            return value
        return value


class _G1Picker:
    def pick(self, value: str) -> str:
        assert value, "Words from a picker"
        return value


_G1_PICKERS = {"a": _G1Picker()}
_G1_KEYED = {"a": _G1_KEY}
_G1_KEYS = [_g1_key]


def _make_a_picker():  # noqa: ANN202  # no hint on purpose: the sweep can't type what it returns
    return _G1Picker()


def _g1_other(value: str) -> str:
    assert value, "Words from a key nobody uses"
    return value


def _g1_param_helper(value: list[str], key: Callable[[str], str] | None) -> list[str]:
    key = key or _g1_key
    try:
        return [key(item) for item in value]
    except ValueError:
        return value


class _G1TableEntrysMethod(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_G1_PICKERS["a"].pick)
        except ValueError:
            return value


class _G1TableEntrysMethodOfACallable(BaseModel):
    """The table is mentioned too, so its callable objects are read as well."""

    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_G1_KEYED["a"].check)
        except ValueError:
            return value


class _G1UntypedLocalsMethod(BaseModel):
    """An untyped value's method could be any candidate's (here the noted picker's)."""

    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        noted = _G1_PICKERS
        holder = _make_a_picker()
        try:
            return sorted(value, key=holder.pick) if noted else value
        except ValueError:
            return value


class _G1MissingAttribute(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_THIS._no_such_key)
        except ValueError, AttributeError:
            return value


class _G1ListEntry(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_G1_KEYS[0])
        except ValueError:
            return value


class _G1AnnotatedLocal(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        key: Callable[[str], str] = _g1_key
        try:
            return sorted(value, key=key)
        except ValueError:
            return value


class _G1UnpacksOnlyItsOwn(BaseModel):
    """Unpacking a literal binds each name to its own item, not the other one."""

    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        key, unused = _g1_key, _g1_other
        del unused
        try:
            return sorted(value, key=key)
        except ValueError:
            return value


class _G1CallsAReassignedParameter(BaseModel):
    """A parameter can hold anything a caller passed, whatever it's reassigned to."""

    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        return _g1_param_helper(value, None)


class _G1CallsANestedDefOrAKey(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        def pick(value: str) -> str:
            return value

        if not value:
            pick = _g1_key
        try:
            pick(value[0])
        except ValueError:
            return value
        return value


class _B3HandedOn(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_make_g1_key())
        except ValueError:
            return value


class _B3Called(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            key = _make_g1_key()
            key(value[0])
        except ValueError:
            return value
        return value


class _B3HandedOnUnguarded(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        return sorted(value, key=_make_g1_key())


class _B3CalledUnguarded(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        key = _make_g1_key()
        key(value[0])
        return value


class _MentionsAMissingName(BaseModel):
    x: list[str] = []

    @field_validator("x")
    @classmethod
    def _rule(cls, value: list[str]) -> list[str]:
        try:
            return sorted(value, key=_NOT_DEFINED_ANYWHERE)  # noqa: F821  # pyright: ignore[reportUndefinedVariable]  # the shape under test
        except ValueError, NameError:
            return value


# Fix 7, ruling 4: an Any-like arm adds nothing to a wildcard's value hint.

_AnyTypeVar = typing.TypeVar("_AnyTypeVar")


class _StarOverADateAndAnAny(BaseModel):
    """Codex's R2-M15."""

    when: date | None = None
    extra: Any = None

    @field_validator("*")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value else value


class _StarOverADateAndAnOptionalAny(BaseModel):
    when: date | None = None
    extra: Any | None = None

    @field_validator("*")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value else value


class _StarOverADateAndAnAnnotatedAny(BaseModel):
    when: date | None = None
    extra: Annotated[Any, "note"] | None = None

    @field_validator("*")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value else value


class _StarOverADateAndAnObject(BaseModel):
    when: date | None = None
    extra: object = None

    @field_validator("*")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value else value


class _StarOverADateAndATypeVar(BaseModel):
    when: date | None = None
    extra: _AnyTypeVar | None = None  # pyright: ignore[reportGeneralTypeIssues]  # a bare TypeVar on purpose

    @field_validator("*")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value else value


class _StarOverADateAndAForwardRef(BaseModel):
    when: date | None = None
    extra: "_NeverDefined | None" = None  # noqa: F821, UP037  # pyright: ignore[reportUndefinedVariable]  # unresolved on purpose

    @field_validator("*")
    @classmethod
    def _rule(cls, value):  # noqa: ANN001, ANN206  # unannotated on purpose
        return value + _span_unhinted() if value else value


# Fix 7, the inventory's other rows.

_GHOST_SPACE: dict[str, Any] = {}
exec("type _GhostTargetAlias = _GhostTarget", _GHOST_SPACE)  # noqa: S102  # an alias whose class isn't in its module
_GhostTargetAlias = _GHOST_SPACE["_GhostTargetAlias"]


class _GhostTarget:
    def __bool__(self) -> bool:
        raise AssertionError("Words from a ghost's __bool__")


class _ReadsAGhostlyValue(BaseModel):
    """An alias naming a class its module can't see (a TYPE_CHECKING import)."""

    x: Any = None

    @field_validator("x")
    @classmethod
    def _rule(cls, value: _GhostTargetAlias) -> Any:
        if value:
            return value
        return value


class _ShiftsThroughALongChain(BaseModel):
    """Past the follower's depth a span counts as one: refused, not let through."""

    when: date | None = None

    @field_validator("when")
    @classmethod
    def _rule(cls, value: date | None) -> object:
        if value is None:
            return value
        step = _untyped_step()
        try:
            d0 = value - _FAR_DAY
            d1 = d0 + step
            d2 = d1 + step
            d3 = d2 + step
            d4 = d3 + step
            d5 = d4 + step
            d6 = d5 + step
            d7 = d6 + step
            d8 = d7 + step
            d9 = d8 + step
            d10 = d9 + step
            d11 = d10 + step
        except OverflowError:
            return value
        return d11 + step


class _Ordered:
    def __lt__(self, other: object) -> bool:
        raise AssertionError("Words from an ordering")


class _SortsAppObjects(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            sorted([_Ordered(), _Ordered()])
        except ValueError:
            return value
        return value


_FIX7_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    ("A01 a keyword splat", _G1KeywordSplat, ["Words from a mentioned key"]),
    ("A02 a starred argument", _G1Starred, ["Words from a mentioned key"]),
    # sorted is handed the key object, so its `check` is read too (fix 8).
    (
        "A03 a conditional callback",
        _G1ConditionalCallback,
        ["Words from a mentioned key", "Words from a mentioned check"],
    ),
    ("A04 a conditional callee", _G1ConditionalCallee, ["Words from a mentioned key"]),
    ("A05 a walrus", _G1Walrus, ["Words from a mentioned key"]),
    ("A06 a table's get, called", _G1TableGetCalled, ["Words from a mentioned key"]),
    ("A07 a table's get, handed on", _G1TableGetHandedOn, ["Words from a mentioned key"]),
    ("A19 a local alias", _G1LocalAlias, ["Words from a mentioned key"]),
    ("A23 an unpacked alias", _G1UnpackedAlias, ["Words from a mentioned key"]),
    ("A28 a parameter default", _G1ParameterDefault, ["Words from a mentioned key"]),
    ("a typed local's method", _G1TypedLocalsMethod, ["Words from a mentioned check"]),
    ("a loop over a table", _G1LoopOverATable, ["Words from a mentioned key"]),
    ("a table entry's method", _G1TableEntrysMethod, ["Words from a picker"]),
    (
        "a table entry's method, the table read too",
        _G1TableEntrysMethodOfACallable,
        ["Words from a mentioned check", "Words from a mentioned key"],
    ),
    ("an untyped local's method", _G1UntypedLocalsMethod, ["Words from a picker"]),
    ("a missing attribute", _G1MissingAttribute, "which isn't there"),
    ("a list entry", _G1ListEntry, ["Words from a mentioned key"]),
    ("an annotated local", _G1AnnotatedLocal, ["Words from a mentioned key"]),
    (
        "an unpacked literal binds its own item",
        _G1UnpacksOnlyItsOwn,
        ["Words from a mentioned key"],
    ),
    ("a reassigned parameter called", _G1CallsAReassignedParameter, "it calls the local name key"),
    ("a nested def or a key called", _G1CallsANestedDefOrAKey, "it calls the local name pick"),
    ("a local alias, called", _CallsALocalAlias, ["Words from a module helper"]),
    ("B3 handed on", _B3HandedOn, ["Words from a key maker"]),
    ("B3 called", _B3Called, ["Words from a key maker"]),
    ("B3 handed on, unguarded", _B3HandedOnUnguarded, "builtins.sorted"),
    ("B3 called, unguarded", _B3CalledUnguarded, "<call on key>"),
    ("a mentioned name that isn't there", _MentionsAMissingName, "isn't a module name"),
    ("R2-M15 a wildcard over a date and Any", _StarOverADateAndAnAny, "date arithmetic"),
    ("a wildcard over a date and Optional[Any]", _StarOverADateAndAnOptionalAny, "date arithmetic"),
    (
        "a wildcard over a date and Annotated[Any]",
        _StarOverADateAndAnAnnotatedAny,
        "date arithmetic",
    ),
    ("a wildcard over a date and object", _StarOverADateAndAnObject, "date arithmetic"),
    ("a wildcard over a date and a TypeVar", _StarOverADateAndATypeVar, "date arithmetic"),
    ("a wildcard over a date and a forward ref", _StarOverADateAndAForwardRef, "date arithmetic"),
    (
        "an alias naming a TYPE_CHECKING class",
        _ReadsAGhostlyValue,
        ["Words from a ghost's __bool__"],
    ),
    ("a span past the follower's depth", _ShiftsThroughALongChain, "date arithmetic"),
    ("sorted on app objects", _SortsAppObjects, ["Words from an ordering"]),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _FIX7_ROWS],
)
def test_each_fix_round_seven_rule_holds(model: type[BaseModel], expected: list[str] | str) -> None:
    _assert_texts(_texts_of(model), expected)


def test_every_builtin_says_which_dunders_it_calls() -> None:
    """A builtin the table doesn't sort would read none of the app's dunders it calls."""
    missing = [
        name
        for name, obj in vars(builtins).items()
        if callable(obj)
        and not (isinstance(obj, type) and issubclass(obj, BaseException))
        and _qualified(obj) not in _BUILTIN_DUNDERS
        and _qualified(obj) not in _NO_DUNDERS
    ]
    assert missing == []


# Fix 7, ruling 3: every special method the walker reads is looked up through the
# MRO, on the class, its base, its metaclass and its metaclass's base.


def _ms_words(name: str) -> Callable[..., Any]:
    """An app method for `name` that says so (one per name, so each has its own code)."""
    return _MS_IMPLS[name]


def _ms_call(*_args: object) -> object:
    raise AssertionError("Words from __call__")


def _ms_init(*_args: object) -> None:
    raise AssertionError("Words from __init__")


def _ms_new(*_args: object) -> object:
    raise AssertionError("Words from __new__")


def _ms_get(*_args: object) -> object:
    raise AssertionError("Words from __get__")


def _ms_bool(*_args: object) -> bool:
    raise AssertionError("Words from __bool__")


def _ms_len(*_args: object) -> int:
    raise AssertionError("Words from __len__")


def _ms_iter(*_args: object) -> Iterator[object]:
    raise AssertionError("Words from __iter__")


def _ms_getitem(*_args: object) -> object:
    raise AssertionError("Words from __getitem__")


def _ms_class_getitem(*_args: object) -> object:
    raise AssertionError("Words from __class_getitem__")


def _ms_missing(*_args: object) -> object:
    raise AssertionError("Words from __missing__")


def _ms_str(*_args: object) -> str:
    raise AssertionError("Words from __str__")


def _ms_eq(*_args: object) -> bool:
    raise AssertionError("Words from __eq__")


def _ms_getattr(*_args: object) -> object:
    raise AssertionError("Words from __getattr__")


def _ms_enter(*_args: object) -> object:
    raise AssertionError("Words from __enter__")


def _ms_lt(*_args: object) -> bool:
    raise AssertionError("Words from __lt__")


def _ms_int(*_args: object) -> int:
    raise AssertionError("Words from __int__")


_MS_IMPLS: dict[str, Callable[..., Any]] = {
    "__call__": _ms_call,
    "__init__": _ms_init,
    "__new__": _ms_new,
    "__get__": _ms_get,
    "__bool__": _ms_bool,
    "__len__": _ms_len,
    "__iter__": _ms_iter,
    "__getitem__": _ms_getitem,
    "__class_getitem__": _ms_class_getitem,
    "__missing__": _ms_missing,
    "__str__": _ms_str,
    "__eq__": _ms_eq,
    "__getattr__": _ms_getattr,
    "__enter__": _ms_enter,
    "__lt__": _ms_lt,
    "__int__": _ms_int,
}

_MS_TARGET: Any = None
_MS_HOLDER: Any = None


def _ms_calls(value: Any) -> object:
    try:
        return _MS_TARGET(value)
    except ValueError:
        return value


def _ms_reads(value: Any) -> object:
    try:
        return _MS_HOLDER.attr
    except ValueError:
        return value


def _ms_truth(value: Any) -> object:
    try:
        if _MS_TARGET:
            return value
    except ValueError:
        return value
    return value


def _ms_sizes(value: Any) -> object:
    try:
        return len(_MS_TARGET)
    except ValueError:
        return value


def _ms_loops(value: Any) -> object:
    try:
        for _ in _MS_TARGET:
            pass
    except ValueError:
        return value
    return value


def _ms_indexes(value: Any) -> object:
    try:
        return _MS_TARGET[value]
    except ValueError:
        return value


def _ms_formats(value: Any) -> object:
    try:
        return f"{_MS_TARGET}"
    except ValueError:
        return value


def _ms_compares(value: Any) -> object:
    try:
        return _MS_TARGET == value
    except ValueError:
        return value


def _ms_looks_up(value: Any) -> object:
    try:
        return _MS_TARGET.missing_attr
    except ValueError:
        return value


def _ms_enters(value: Any) -> object:
    try:
        with _MS_TARGET:
            pass
    except ValueError:
        return value
    return value


def _ms_sorts(value: Any) -> object:
    try:
        return sorted([_MS_TARGET, _MS_TARGET])
    except ValueError:
        return value


def _ms_converts(value: Any) -> object:
    try:
        return int(_MS_TARGET)
    except ValueError:
        return value


#: Each special method: the code that runs it, and which of own, inherited, metaclass
#: and inherited metaclass apply (a metaclass's `__init__` runs at import, a
#: descriptor's `__get__` is its own class's, a dict's `__missing__` is the dict's).
_MS_FORMS: dict[str, tuple[Callable[..., object], tuple[str, ...]]] = {
    "__call__": (_ms_calls, ("own", "inherited", "metaclass", "inherited metaclass")),
    "__init__": (_ms_calls, ("own", "inherited")),
    "__new__": (_ms_calls, ("own", "inherited")),
    "__get__": (_ms_reads, ("own", "inherited")),
    "__bool__": (_ms_truth, ("own", "inherited", "metaclass", "inherited metaclass")),
    "__len__": (_ms_sizes, ("own", "inherited", "metaclass", "inherited metaclass")),
    "__iter__": (_ms_loops, ("own", "inherited", "metaclass", "inherited metaclass")),
    "__getitem__": (_ms_indexes, ("own", "inherited", "metaclass", "inherited metaclass")),
    "__class_getitem__": (_ms_indexes, ("own", "inherited")),
    "__missing__": (_ms_indexes, ("own", "inherited")),
    "__str__": (_ms_formats, ("own", "inherited", "metaclass", "inherited metaclass")),
    "__eq__": (_ms_compares, ("own", "inherited", "metaclass", "inherited metaclass")),
    "__getattr__": (_ms_looks_up, ("own", "inherited", "metaclass", "inherited metaclass")),
    "__enter__": (_ms_enters, ("own", "inherited", "metaclass", "inherited metaclass")),
    "__lt__": (_ms_sorts, ("own", "inherited", "metaclass", "inherited metaclass")),
    "__int__": (_ms_converts, ("own", "inherited", "metaclass", "inherited metaclass")),
}


def _ms_class(
    name: str, bases: tuple[type, ...], body: dict[str, object], meta: type = type
) -> type:
    return meta(name, bases, {"__module__": __name__, **body})


def _ms_case(method: str, kind: str) -> dict[str, object]:
    """The globals one case runs with: a class whose own, base's, metaclass's or base
    metaclass's `method` is the app's, as the thing the code uses."""
    impl: object = _MS_IMPLS[method]
    if method == "__class_getitem__":
        impl = classmethod(_ms_class_getitem)
    base: tuple[type, ...] = (dict,) if method == "__missing__" else ()
    if kind in ("own", "inherited"):
        klass = _ms_class("_MsOwn", base, {method: impl})
        if kind == "inherited":
            klass = _ms_class("_MsChild", (klass,), {})
        if method in ("__init__", "__new__", "__class_getitem__"):
            return {"_MS_TARGET": klass}
        if method == "__get__":
            holder = _ms_class("_MsHolder", (), {"attr": klass()})
            return {"_MS_HOLDER": holder()}
        return {"_MS_TARGET": klass()}
    # A metaclass with its own `__eq__` needs a `__hash__` for its classes to be usable.
    meta = _ms_class("_MsMeta", (type,), {method: impl, "__hash__": type.__hash__})
    if kind == "inherited metaclass":
        meta = _ms_class("_MsChildMeta", (meta,), {})
    return {"_MS_TARGET": _ms_class("_MsBuilt", (), {}, meta)}


@pytest.mark.parametrize(
    ("method", "kind"),
    [(method, kind) for method, (_, kinds) in _MS_FORMS.items() for kind in kinds],
)
def test_every_special_method_is_looked_up_through_the_mro(method: str, kind: str) -> None:
    template, _ = _MS_FORMS[method]
    names = {**template.__globals__, **_ms_case(method, kind)}
    func = types.FunctionType(template.__code__, names, template.__name__)
    ctx = _Context(set())
    texts = [*_raised_texts(func, _MOwner, ctx), *ctx.settle()]
    assert sorted(set(texts)) == [f"Words from {method}"]


_MS_ERROR_META = _ms_class("_MsErrorMeta", (type,), {"__call__": _ms_call})


def _ms_error_class(inherited: bool) -> type[BaseException]:
    meta = _ms_class("_MsErrorChildMeta", (_MS_ERROR_META,), {}) if inherited else _MS_ERROR_META
    return cast("type[BaseException]", _ms_class("_MsError", (ValueError,), {}, meta))


@pytest.mark.parametrize("inherited", [False, True], ids=["own metaclass", "inherited metaclass"])
def test_an_errors_metaclass_call_is_found_through_the_mro(inherited: bool) -> None:
    texts = list(_init_texts(_ms_error_class(inherited), _Context(set())))
    assert any("its metaclass has its own __call__" in text for text in texts), texts


# Fix 7b: a library function (not a builtin) handed an app object reads its hooks.
# Since fix 8 that's every app method the object has (`_Walker.received`).


class _Copyable:
    def __copy__(self) -> Self:
        raise AssertionError("Words from a __copy__")

    def __deepcopy__(self, memo: object) -> Self:
        raise AssertionError("Words from a __deepcopy__")

    def __reduce__(self) -> str:
        raise AssertionError("Words from a __reduce__")


class _CopyableChild(_Copyable):
    """Its hooks come from its base: found through the MRO."""


class _CopyableOverride(_Copyable):
    def __copy__(self) -> Self:
        raise AssertionError("Words from an overriding __copy__")


def _copies_one(item: _Copyable) -> object:
    try:
        return copy.copy(item)
    except ValueError:
        return item


class _CopiesATypedValue(BaseModel):
    """Typed as the base, it can be any app subclass: theirs are read too."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        _copies_one(_COPYABLE)
        return value


class _CopyBase:
    def __copy__(self) -> object:
        return self.words()

    def words(self) -> object:
        return self


class _CopyChild(_CopyBase):
    def words(self) -> object:
        raise AssertionError("Words from the copied object's own class")


_COPY_CHILD = _CopyChild()


class _CopiesThroughAnInheritedHook(BaseModel):
    """The base's `__copy__` runs with the object's own class as `self`."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            copy.copy(_COPY_CHILD)
        except ValueError:
            return value
        return value


class _AppMapping(dict[str, object]):
    def items(self) -> Any:
        raise AssertionError("Words from a mapping's items")


def _app_default(value: object) -> object:
    raise AssertionError("Words from a JSON default")


_COPYABLE = _Copyable()
_COPYABLE_CHILD = _CopyableChild()
_APP_MAPPING = _AppMapping()
_PRINTER = pprint.PrettyPrinter()


class _CopiesAnAppObject(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            copy.copy(_COPYABLE)
        except ValueError:
            return value
        return value


class _CopiesAnInheritingAppObject(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            copy.copy(_COPYABLE_CHILD)
        except ValueError:
            return value
        return value


class _DeepCopiesAnAppObject(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            copy.deepcopy(_COPYABLE)
        except ValueError:
            return value
        return value


class _PicklesAnAppObject(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            pickle.dumps(_COPYABLE)
        except ValueError:
            return value
        return value


class _DumpsAnAppMapping(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            json.dumps(_APP_MAPPING)
        except ValueError:
            return value
        return value


class _DumpsWithAnAppDefault(BaseModel):
    """`default` is read as a callable the call mentions (ruling 2)."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            json.dumps(value, default=_app_default)
        except ValueError:
            return value
        return value


class _FormatsAnAppObject(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            pprint.pformat(_COPYABLE)
        except ValueError:
            return value
        return value


class _FormatsAnAppClass(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            pprint.pformat(_Copyable)
        except ValueError:
            return value
        return value


class _FormatsThroughAPrinter(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            _PRINTER.pformat(_COPYABLE)
        except ValueError:
            return value
        return value


class _BuildsALibraryMappingFromAnAppObject(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            collections.OrderedDict(_APP_MAPPING)
        except ValueError:
            return value
        return value


class _FormatsAString(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            pprint.pformat(value)
        except ValueError:
            return value
        return value


class _FormatsAnUntypedValue(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            pprint.pformat(_untyped_step())
        except ValueError:
            return value
        return value


class _CopiesAString(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        try:
            copy.copy(value)
        except ValueError:
            return value
        return value


#: Fix 8: every library function handed an app object reads all its app methods, so
#: each row reads the class's whole family; the unlisted ones used to be refused.
_COPY_FAMILY = [
    "Words from a __copy__",
    "Words from a __deepcopy__",
    "Words from a __reduce__",
    "Words from an overriding __copy__",
]
_FIX7B_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    (
        "copy.copy on an app object (its app subclasses' hooks too, as for any typed value)",
        _CopiesAnAppObject,
        _COPY_FAMILY,
    ),
    (
        "copy.copy on an object whose hooks it inherits",
        _CopiesAnInheritingAppObject,
        ["Words from a __copy__", "Words from a __deepcopy__", "Words from a __reduce__"],
    ),
    (
        "an inherited hook reads the object's own class",
        _CopiesThroughAnInheritedHook,
        ["Words from the copied object's own class"],
    ),
    ("copy.deepcopy", _DeepCopiesAnAppObject, _COPY_FAMILY),
    ("pickle.dumps", _PicklesAnAppObject, _COPY_FAMILY),
    ("copy.copy on a typed value", _CopiesATypedValue, _COPY_FAMILY),
    ("json.dumps on an app mapping", _DumpsAnAppMapping, ["Words from a mapping's items"]),
    ("json.dumps with an app default", _DumpsWithAnAppDefault, ["Words from a JSON default"]),
    ("an unlisted function handed an app object", _FormatsAnAppObject, _COPY_FAMILY),
    ("an unlisted function handed an app class", _FormatsAnAppClass, _COPY_FAMILY),
    ("an unlisted method handed an app object", _FormatsThroughAPrinter, _COPY_FAMILY),
    (
        "a library class built from an app object",
        _BuildsALibraryMappingFromAnAppObject,
        ["Words from a mapping's items"],
    ),
    ("the unlisted function handed a str", _FormatsAString, []),
    ("the unlisted function handed an untyped value", _FormatsAnUntypedValue, []),
    ("copy.copy on a str", _CopiesAString, []),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _FIX7B_ROWS],
)
def test_each_fix_round_seven_b_rule_holds(
    model: type[BaseModel], expected: list[str] | str
) -> None:
    _assert_texts(_texts_of(model), expected)


# Fix 7c: every way code runs an app dunder without naming it. Each probe hands a
# typed app object to one path under a ValueError `try`; a guard does the same with
# a str, an int or an untyped value.


class _Keyed:
    def __hash__(self) -> int:
        raise AssertionError("Words from __hash__")

    def __eq__(self, other: object) -> bool:
        raise AssertionError("Words from __eq__")


class _Indexed:
    def __index__(self) -> int:
        raise AssertionError("Words from __index__")


class _Texty:
    def __format__(self, spec: str) -> str:
        raise AssertionError("Words from __format__")


class _Iterated:
    def __iter__(self) -> Iterator[object]:
        raise AssertionError("Words from __iter__")


class _LengthHinted:
    def __length_hint__(self) -> int:
        raise AssertionError("Words from __length_hint__")


class _Guarded:
    name = "guarded"

    def __getattribute__(self, name: str) -> object:
        raise AssertionError("Words from __getattribute__")

    def helper(self) -> object:
        return self


class _AppSetter:
    def __get__(self, instance: object, owner: type | None = None) -> object:
        return self

    def __set__(self, instance: object, value: object) -> None:
        raise AssertionError("Words from __set__")


class _HasASetter:
    x = _AppSetter()


class _HasAPropertySetter:
    @property
    def x(self) -> int:
        return 1

    @x.setter
    def x(self, value: int) -> None:
        raise AssertionError("Words from a property's setter")


class _OpaqueSetter:
    """A data descriptor whose `__set__` isn't app code the sweep can read."""

    __set__ = staticmethod(setattr)


class _HasAnOpaqueSetter:
    x = _OpaqueSetter()


class _AppSetterChild(_AppSetter):
    """Its `__set__` comes from its base: found through the MRO."""


class _HasAnInheritedSetter:
    x = _AppSetterChild()


class _Part7c:
    def __eq__(self, other: object) -> bool:
        raise AssertionError("Words from a part's __eq__")


class _Outer7c(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    part: _Part7c | None = None


def _compares_a_part(outer: _Outer7c, other: object) -> bool:
    try:
        return outer.part == other
    except ValueError:
        return False


def _make_a_bag():  # noqa: ANN202  # no hint on purpose: the sweep can't type what it returns
    return set()


def _t_set_add(cls: Any, value: Any, operand: Any) -> object:
    try:
        seen: set[object] = set()
        seen.add(operand)
    except ValueError:
        return value
    return value


def _t_set_update(cls: Any, value: Any, operand: Any) -> object:
    try:
        seen: set[object] = set()
        seen.update([operand])
    except ValueError:
        return value
    return value


def _t_list_index(cls: Any, value: Any, operand: Any) -> object:
    try:
        items: list[object] = []
        items.index(operand)
    except ValueError:
        return value
    return value


def _t_list_sort(cls: Any, value: Any, operand: Any) -> object:
    try:
        items: list[object] = [operand]
        items.sort()  # pyright: ignore[reportCallIssue]  # the shape under test
    except ValueError:
        return value
    return value


def _t_list_append(cls: Any, value: Any, operand: Any) -> object:
    try:
        items: list[object] = []
        items.append(operand)
    except ValueError:
        return value
    return value


def _t_dict_get(cls: Any, value: Any, operand: Any) -> object:
    try:
        table: dict[object, int] = dict()  # noqa: C408  # a literal asks the key dunders itself
        table.get(operand)
    except ValueError:
        return value
    return value


def _t_str_join(cls: Any, value: Any, operand: Any) -> object:
    try:
        ", ".join([operand])
    except ValueError:
        return value
    return value


def _t_str_format(cls: Any, value: Any, operand: Any) -> object:
    try:
        "{0}".format(operand)  # noqa: UP030, UP032  # the shape under test
    except ValueError:
        return value
    return value


def _t_str_method(cls: Any, value: str, operand: Any) -> object:
    try:
        value.startswith(operand)
    except ValueError:
        return value
    return value


def _t_unsorted_method(cls: Any, value: Any, operand: Any) -> object:
    try:
        items: list[object] = []
        items.__eq__(operand)
    except ValueError:
        return value
    return value


def _t_untyped_receiver(cls: Any, value: Any, operand: Any) -> object:
    try:
        bag = _make_a_bag()
        bag.add(operand)
    except ValueError:
        return value
    return value


def _t_membership(cls: Any, value: Any, operand: Any) -> object:
    try:
        return operand in [1]
    except ValueError:
        return value


def _t_percent(cls: Any, value: str, operand: Any) -> object:
    try:
        template = value
        return template % operand
    except ValueError, ArithmeticError:
        return value


def _t_unpacking(cls: Any, value: Any, operand: Any) -> object:
    try:
        first, second = operand
    except ValueError:
        return value
    return first, second


def _t_list_of(cls: Any, value: Any, operand: Any) -> object:
    try:
        return list(operand)
    except ValueError:
        return value


def _t_mapping_key(cls: Any, value: Any, operand: Any) -> object:
    try:
        table: dict[object, int] = dict()  # noqa: C408  # a literal asks the key dunders itself
        return table[operand]
    except ValueError, KeyError:
        return value


def _t_sequence_index(cls: Any, value: Any, operand: Any) -> object:
    try:
        items: list[int] = [1]
        return items[operand]
    except ValueError, IndexError:
        return value


def _t_slice_bound(cls: Any, value: Any, operand: Any) -> object:
    try:
        items: list[int] = [1]
        return items[operand:]
    except ValueError:
        return value


def _t_literal_key(cls: Any, value: Any, operand: Any) -> object:
    try:
        return {operand: 1}
    except ValueError:
        return value


def _t_attribute(cls: Any, value: Any, operand: Any) -> object:
    try:
        return operand.name
    except ValueError:
        return value


def _t_descriptor_store(cls: Any, value: Any, operand: Any) -> object:
    try:
        operand.x = 1
    except ValueError:
        return value
    return value


def _t_mapping_store(cls: Any, value: Any, operand: Any) -> object:
    try:
        table: dict[object, int] = dict()  # noqa: C408  # a literal asks the key dunders itself
        table[operand] = 1
    except ValueError:
        return value
    return value


def _t_method_call(cls: Any, value: Any, operand: Any) -> object:
    try:
        return operand.helper()
    except ValueError:
        return value


def _t_comparison(cls: Any, value: Any, operand: Any) -> object:
    try:
        return operand == 1
    except ValueError:
        return value


#: Each path (the inventory's row), the app class its operand is typed as, and what
#: has to be read; with a str, an int or no type at all, nothing may change. Since fix
#: 8 a builtin method handed the object reads all its methods (m3, m5, m9, m12).
_FIX7C_PATHS: dict[str, tuple[Callable[..., object], type, list[str] | str]] = {
    "m1 set.add": (_t_set_add, _Keyed, ["Words from __eq__", "Words from __hash__"]),
    "m2 set.update": (_t_set_update, _Keyed, ["Words from __eq__", "Words from __hash__"]),
    "m3 list.index": (_t_list_index, _Keyed, ["Words from __eq__", "Words from __hash__"]),
    "m4 list.sort": (_t_list_sort, _Ordered, ["Words from an ordering"]),
    "m5 list.append": (_t_list_append, _Keyed, ["Words from __eq__", "Words from __hash__"]),
    "m6 dict.get": (_t_dict_get, _Keyed, ["Words from __eq__", "Words from __hash__"]),
    "m9 str.join": (_t_str_join, _Keyed, ["Words from __eq__", "Words from __hash__"]),
    "m10 str.format": (_t_str_format, _Texty, ["Words from __format__"]),
    "m11 a str method": (_t_str_method, _Indexed, ["Words from __index__"]),
    "m12 an unsorted method": (
        _t_unsorted_method,
        _Keyed,
        ["Words from __eq__", "Words from __hash__"],
    ),
    "m13 an untyped receiver's .add": (
        _t_untyped_receiver,
        _Keyed,
        ["Words from __eq__", "Words from __hash__"],
    ),
    "s1 a comparison": (_t_comparison, _Keyed, ["Words from __eq__"]),
    "s2 in": (_t_membership, _Keyed, ["Words from __eq__", "Words from __hash__"]),
    "s6 % with a str on the left": (_t_percent, _Texty, ["Words from __format__"]),
    "s11 unpacking": (_t_unpacking, _Iterated, ["Words from __iter__"]),
    "s12 list()": (_t_list_of, _LengthHinted, ["Words from __length_hint__"]),
    "s14 a mapping key": (_t_mapping_key, _Keyed, ["Words from __eq__", "Words from __hash__"]),
    "s14 a sequence index": (_t_sequence_index, _Indexed, ["Words from __index__"]),
    "s14 a slice bound": (_t_slice_bound, _Indexed, ["Words from __index__"]),
    "s14 a mapping key stored": (
        _t_mapping_store,
        _Keyed,
        ["Words from __eq__", "Words from __hash__"],
    ),
    "s15 a literal key": (_t_literal_key, _Keyed, ["Words from __eq__", "Words from __hash__"]),
    "s18 a method it has": (_t_method_call, _Guarded, ["Words from __getattribute__"]),
    "s19 an inherited data descriptor": (
        _t_descriptor_store,
        _HasAnInheritedSetter,
        ["Words from __set__"],
    ),
    "s19 a setter that can't be read": (
        _t_descriptor_store,
        _HasAnOpaqueSetter,
        "_OpaqueSetter.__set__ can't be read",
    ),
    "s19 a property's setter": (
        _t_descriptor_store,
        _HasAPropertySetter,
        ["Words from a property's setter"],
    ),
    "s18 an attribute it has": (_t_attribute, _Guarded, ["Words from __getattribute__"]),
    "s19 a data descriptor": (_t_descriptor_store, _HasASetter, ["Words from __set__"]),
}


def _fix7c_texts(template: Callable[..., object], operand: type | None) -> list[str]:
    func = types.FunctionType(template.__code__, template.__globals__, template.__name__)
    hints = {k: v for k, v in typing.get_type_hints(template).items() if k != "operand"}
    func.__annotations__ = hints if operand is None else {**hints, "operand": operand}
    ctx = _Context(set())
    return [*_raised_texts(func, _MOwner, ctx), *ctx.settle()]


@pytest.mark.parametrize("path", list(_FIX7C_PATHS))
def test_every_implicit_dunder_path_reads_a_typed_app_operand(path: str) -> None:
    template, operand, expected = _FIX7C_PATHS[path]
    _assert_texts(_fix7c_texts(template, operand), expected)


@pytest.mark.parametrize("operand", [str, int, None], ids=["a str", "an int", "untyped"])
@pytest.mark.parametrize("path", list(_FIX7C_PATHS))
def test_every_implicit_dunder_path_leaves_other_operands_alone(
    path: str, operand: type | None
) -> None:
    template, _, _ = _FIX7C_PATHS[path]
    assert _fix7c_texts(template, operand) == []


class _ComparesAFieldOfAField(BaseModel):
    """s25: `outer.part` is typed by `_Outer7c`'s field, so its class's `__eq__` is read."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        _compares_a_part(_Outer7c(), value)
        return value


def _cast_then_compares(value: object) -> bool:
    thing = cast("_Keyed", value)
    try:
        return thing in [1]
    except ValueError:
        return False


class _ComparesACastValue(BaseModel):
    """s25: a local typed by a cast is typed, so its class's dunders are read."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        _cast_then_compares(value)
        return value


def test_a_local_typed_by_a_cast_is_read() -> None:
    assert sorted(set(_texts_of(_ComparesACastValue))) == [
        "Words from __eq__",
        "Words from __hash__",
    ]


def test_a_field_of_a_typed_value_is_read() -> None:
    assert sorted(set(_texts_of(_ComparesAFieldOfAField))) == ["Words from a part's __eq__"]


def test_every_container_method_says_which_dunders_it_calls() -> None:
    """A container method nobody sorted would read none of the app's dunders it calls on
    an untyped value, which has no closure for the over-read."""
    missing = [
        f"builtins.{kind.__name__}.{name}"
        for kind in (list, tuple, dict, set, frozenset)
        for name in vars(kind)
        if not name.startswith("_") and _builtin_dunders(f"builtins.{kind.__name__}.{name}") is None
    ]
    assert missing == []


# Fix 8, ruling 3: non-app code handed an app object can call anything on it, so every
# app method in the object's closure is read: its class, what its typed fields hold,
# their app subclasses.


class _Writer8:
    def write(self, text: str) -> int:
        raise AssertionError("Words from a writer")


def _dumps_into(data: dict[str, int], writer: _Writer8) -> None:
    try:
        json.dump(data, writer)
    except ValueError:
        return


class _DumpsIntoAnAppWriter(BaseModel):
    """R2-M17: `json.dump` calls the writer's `write`."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        _dumps_into({"x": value}, _Writer8())
        return value


class _DeepCopied8:
    def __deepcopy__(self, memo: object) -> Self:
        raise AssertionError("Words from an item's __deepcopy__")


_DEEP_COPIED = _DeepCopied8()


class _DeepCopiesAListOfAppObjects(BaseModel):
    """R2-M18: `deepcopy` reaches an app object inside a container."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            copy.deepcopy([_DEEP_COPIED])
        except ValueError:
            return value
        return value


class _Settable8:
    @property
    def x(self) -> int:
        return 1

    @x.setter
    def x(self, value: int) -> None:
        raise AssertionError("Words from a setter setattr runs")


_SETTABLE = _Settable8()


class _SetsThroughSetattr(BaseModel):
    """R2-M19: `setattr` runs a property's setter."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            setattr(_SETTABLE, "x", value)  # noqa: B010  # the shape under test
        except ValueError:
            return value
        return value


class _Field8:
    def __eq__(self, other: object) -> bool:
        raise AssertionError("Words from a field's __eq__")

    __hash__ = None  # pyright: ignore[reportAssignmentType]  # comparable, so unhashable


@dataclasses.dataclass
class _Pair8:
    field: _Field8


_PAIR_A = _Pair8(_Field8())
_PAIR_B = _Pair8(_Field8())


class _ComparesDataclasses(BaseModel):
    """H-4: the `__eq__` dataclasses wrote compares the fields."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            if _PAIR_A == _PAIR_B:
                return value
        except ValueError:
            return value
        return value


class _Loud8:
    @property
    def loud(self) -> str:
        raise AssertionError("Words from a getter hasattr runs")


_LOUD = _Loud8()


class _AsksHasattr(BaseModel):
    """H-4: `hasattr` runs the getter, like `getattr`."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            hasattr(_LOUD, "loud")
        except ValueError:
            return value
        return value


class _FormatsItselfWithAComputedField(BaseModel):
    """H-4: pydantic's own `__str__` runs the computed field's getter."""

    x: str = ""

    @computed_field
    @property
    def loud(self) -> str:
        raise AssertionError("Words from a computed field")

    @model_validator(mode="after")
    def _rule(self) -> Self:
        try:
            shown = f"{self}"
        except ValueError:
            return self
        return self if shown else self


class _CallsAnAttrgetter(BaseModel):
    """B3: the callee is a call's result, so what it does to the object stays out."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            operator.attrgetter("loud")(_LOUD)
        except ValueError:
            return value
        return value


class _Annotated8:
    count: int = 0
    label: str = ""

    def words(self) -> str:
        raise AssertionError("Words from an annotated class")


_ANNOTATED = _Annotated8()


class _FormatsAnAnnotatedObject(BaseModel):
    """The `__annotate__` the compiler writes builds hints, so it adds no refusal."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            pprint.pformat(_ANNOTATED)
        except ValueError:
            return value
        return value


class _ReadsItsFieldsSet(BaseModel):
    """`model_fields_set` is a property whose getter pydantic wrote."""

    x: int = 0

    @model_validator(mode="after")
    def _rule(self) -> Self:
        if "x" in self.model_fields_set:
            return self
        return self

    def words(self) -> str:
        raise AssertionError("Words from a model a library getter is handed")


class _Kind8(enum.Enum):
    A = "a"

    def words(self) -> str:
        raise AssertionError("Words from an enum's method")


def _reads_a_member_value(kind: _Kind8) -> object:
    try:
        return kind.value
    except ValueError:
        return None


class _ReadsAnEnumValue(BaseModel):
    """Reading `value` off a member runs enum's own descriptor, handed the member."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        _reads_a_member_value(_Kind8.A)
        return value


class _MetaCall8(type):
    def __call__(cls, *args: object, **kwargs: object) -> object:
        raise AssertionError("Words from a handed class's metaclass")

    def describe(cls) -> str:
        raise AssertionError("Words from a metaclass method")


class _HandedWithItsMetaclass8(metaclass=_MetaCall8):
    pass


class _FormatsAClassWithAnAppMetaclass(BaseModel):
    """A class handed on brings its metaclass (whose own subclasses are found too)."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            pprint.pformat(_HandedWithItsMetaclass8)
        except ValueError:
            return value
        return value


class _Built8(BaseModel):
    x: int = 0

    def words(self) -> str:
        raise AssertionError("Words from a built model's method")


class _BuildsAnAppModel(BaseModel):
    """pydantic builds the model, handed the new object."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            _Built8(x=value)
        except ValueError:
            return value
        return value


class _AppList8(list[int]):
    def words(self) -> str:
        raise AssertionError("Words from an app list's method")


_APP_LIST = _AppList8()
_COPIES_THE_APP_LIST = _APP_LIST.copy
_COPIES_AN_APP_OBJECT = functools.partial(copy.copy, _DEEP_COPIED)


def _copies_a_typed_list(items: _AppList8) -> object:
    try:
        return items.copy()
    except ValueError:
        return None


class _CallsALibraryMethodOnAnAppObject(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        _copies_a_typed_list(_APP_LIST)
        return value


class _CallsABoundLibraryMethod(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            _COPIES_THE_APP_LIST()
        except ValueError:
            return value
        return value


class _CallsAPartialBindingAnAppObject(BaseModel):
    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        try:
            _COPIES_AN_APP_OBJECT()
        except ValueError:
            return value
        return value


# What a value can hold, each way the sweep types it, and what an object's closure
# takes in, each way: one probe apiece, all handing the value to `pprint.pformat`.


def _formats_items(items: list[_Copyable]) -> None:
    try:
        pprint.pformat(items)
    except ValueError:
        return


type _Copyables8 = list[_Copyable]


def _formats_aliased(items: _Copyables8) -> None:
    try:
        pprint.pformat(items)
    except ValueError:
        return


def _some_copyables() -> list[_Copyable]:
    return []


class _Parts8:
    @property
    def parts(self) -> list[_Copyable]:
        return []


def _formats_parts(holder: _Parts8) -> None:
    try:
        pprint.pformat(holder.parts)
    except ValueError:
        return


class _Holder8:
    def __init__(self) -> None:
        self.item = _Copyable()


class _KeyObject8:
    def words(self) -> str:
        raise AssertionError("Words from a key object")


class _HoldsBase8:
    part: _Copyable | None = None


class _HoldsChild8(_HoldsBase8):
    """Its field comes from its base's annotation."""


def _formats_holder(holder: _HoldsChild8) -> None:
    try:
        pprint.pformat(holder)
    except ValueError:
        return


class _ComputesParts8(BaseModel):
    """The computed field's type is only in the decorator."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @computed_field(return_type=list[_Copyable])
    @property
    def parts(self) -> object:
        return []


class _Part8Model(BaseModel):
    def words(self) -> str:
        raise AssertionError("Words from a part model")


class _Box8[T](BaseModel):
    item: T | None = None


def _formats_a_box(box: _Box8[_Part8Model]) -> None:
    try:
        pprint.pformat(box)
    except ValueError:
        return


class _Cached8:
    @functools.cached_property
    def loud(self) -> str:
        raise AssertionError("Words from a cached property")


class _Async8:
    async def later(self) -> None:
        raise AssertionError("Words from an async method")

    def now(self) -> None:
        raise AssertionError("Words from a sync method")


class _AppUserDict8(collections.UserDict[str, int]):
    def words(self) -> str:
        raise AssertionError("Words from an app UserDict")


class _DescribedError(Exception):
    def describe(self) -> str:
        raise AssertionError("Words from an app error's method")


_HOLDER = _Holder8()
_KEY_TABLE = {_KeyObject8(): 1}
_COPYABLES = [_Copyable()]
_PARTS = _Parts8()
_COMPUTES_PARTS = _ComputesParts8()
_CACHED = _Cached8()
_ASYNC = _Async8()
_APP_USER_DICT = _AppUserDict8()
_GETS_FROM_THE_APP_DICT = _APP_USER_DICT.get


class _HandsOnItsItems(BaseModel):
    items: list[_Part8Model] = []

    @model_validator(mode="after")
    def _rule(self) -> Self:
        try:
            pprint.pformat(self.items)
        except ValueError:
            return self
        return self


def _splats() -> None:
    try:
        pprint.pformat(*[_COPYABLE])  # pyright: ignore[reportArgumentType]  # the shape under test
    except ValueError:
        return


def _annotated_local() -> None:
    items: list[_Copyable] = []
    try:
        pprint.pformat(items)
    except ValueError:
        return


def _assigned_local() -> None:
    items = [_COPYABLE]
    try:
        pprint.pformat(items)
    except ValueError:
        return


def _returned() -> None:
    try:
        pprint.pformat(_some_copyables())
    except ValueError:
        return


def _hinted_parameter() -> None:
    _formats_items([])


def _aliased_parameter() -> None:
    _formats_aliased([])


def _property_hint() -> None:
    _formats_parts(_PARTS)


def _attribute_of_an_attribute() -> None:
    try:
        pprint.pformat(_HOLDER)
    except ValueError:
        return


def _mapping_keys() -> None:
    try:
        pprint.pformat(_KEY_TABLE)
    except ValueError:
        return


def _list_items() -> None:
    try:
        pprint.pformat(_COPYABLES)
    except ValueError:
        return


def _base_annotation() -> None:
    _formats_holder(_HoldsChild8())


def _computed_field_type() -> None:
    try:
        pprint.pformat(_COMPUTES_PARTS)
    except ValueError:
        return


def _holder_with_a_property() -> None:
    try:
        pprint.pformat(_PARTS)
    except ValueError:
        return


def _generic_model_field() -> None:
    _formats_a_box(_Box8())


def _cached_property() -> None:
    try:
        pprint.pformat(_CACHED)
    except ValueError:
        return


def _async_method() -> None:
    try:
        pprint.pformat(_ASYNC)
    except ValueError:
        return


def _builds_an_error_from_an_app_object() -> None:
    try:
        RuntimeError(_COPYABLE)
    except ValueError:
        return


def _builds_an_app_error() -> None:
    try:
        _DescribedError("x")
    except ValueError:
        return


def _adds_to_an_untyped_bag() -> None:
    try:
        bag = _make_a_bag()
        bag.add(_COPYABLE)
    except ValueError:
        return


def _gets_through_a_bound_library_method() -> None:
    try:
        _GETS_FROM_THE_APP_DICT("k")
    except ValueError:
        return


class _TwoProps8:
    @property
    def loud(self) -> str:
        raise AssertionError("Words from the named getter")

    @property
    def other(self) -> str:
        raise AssertionError("Words from an unnamed getter")


def _gets_a_named_property_untyped() -> object:
    seen = _TwoProps8  # a candidate, so an untyped value could be one
    try:
        return getattr(_untyped_step(), "loud"), seen  # noqa: B009  # the shape under test
    except ValueError:
        return None


def _probe_texts(probe: Callable[..., object]) -> list[str]:
    """What reading one probe function finds, with every candidate settled."""
    ctx = _Context(set())
    return [*_raised_texts(probe, _MOwner, ctx), *ctx.settle()]


_FIX8_HELD: list[tuple[str, Callable[[], object], list[str]]] = [
    ("a splat", _splats, _COPY_FAMILY),
    ("a parameter's hint", _hinted_parameter, _COPY_FAMILY),
    ("an alias's hint", _aliased_parameter, _COPY_FAMILY),
    ("an annotated local", _annotated_local, _COPY_FAMILY),
    ("an assigned local", _assigned_local, _COPY_FAMILY),
    ("a call's return hint", _returned, _COPY_FAMILY),
    ("a property's return hint", _property_hint, _COPY_FAMILY),
    ("an attribute's attribute", _attribute_of_an_attribute, _COPY_FAMILY),
    ("a mapping's keys", _mapping_keys, ["Words from a key object"]),
    ("a list's items", _list_items, _COPY_FAMILY),
    ("a base's annotation", _base_annotation, _COPY_FAMILY),
    ("a computed field's type", _computed_field_type, _COPY_FAMILY),
    ("a property's type, the holder handed on", _holder_with_a_property, _COPY_FAMILY),
    ("a generic model's field", _generic_model_field, ["Words from a part model"]),
    ("a cached property", _cached_property, ["Words from a cached property"]),
    ("an async method stays unread", _async_method, ["Words from a sync method"]),
    (
        "getattr names the one property an untyped value runs",
        _gets_a_named_property_untyped,
        ["Words from the named getter"],
    ),
    ("a library class built from an app object", _builds_an_error_from_an_app_object, _COPY_FAMILY),
    ("an app exception built", _builds_an_app_error, ["Words from an app error's method"]),
    ("an untyped receiver handed an app object", _adds_to_an_untyped_bag, _COPY_FAMILY),
    (
        "a library method bound to an app object",
        _gets_through_a_bound_library_method,
        ["Words from an app UserDict"],
    ),
]


@pytest.mark.parametrize(
    ("body", "expected"),
    [pytest.param(body, expected, id=row) for row, body, expected in _FIX8_HELD],
)
def test_every_way_a_value_holds_an_app_object_is_handed_on(
    body: Callable[[], object], expected: list[str]
) -> None:
    _assert_texts(_probe_texts(body), expected)


def test_a_model_field_holding_app_models_is_handed_on() -> None:
    _assert_texts(_texts_of(_HandsOnItsItems), ["Words from a part model"])


class _Compared8:
    def __eq__(self, other: object) -> bool:
        raise AssertionError("Words from a table item's __eq__")

    __hash__ = None  # pyright: ignore[reportAssignmentType]  # comparable, so unhashable


_COMPARED_TABLE = {"k": _Compared8()}


def _compares_an_item(table):  # noqa: ANN001, ANN202  # untyped on purpose: B1 inside
    try:
        return table["k"] == 1
    except ValueError:
        return False


class _HandsATableToAnAppHelper(BaseModel):
    """App code isn't library code, so nothing is over-read; the helper's untyped
    `==` reaches the item's class only because the table's items are noted."""

    x: int = 0

    @field_validator("x")
    @classmethod
    def _rule(cls, value: int) -> int:
        _compares_an_item(_COMPARED_TABLE)
        return value


class _Fielded8:
    def __eq__(self, other: object) -> bool:
        raise AssertionError("Words from a field type's __eq__")

    __hash__ = None  # pyright: ignore[reportAssignmentType]  # comparable, so unhashable


class _ComparesBeforeValidation(BaseModel):
    """The input is untyped before validation, but it can only be what the fields hold."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    part: _Fielded8 | None = None

    @field_validator("part", mode="before")
    @classmethod
    def _rule(cls, value: object) -> object:
        if value == 1:
            return None
        return value


def test_a_field_types_dunder_is_read_on_untyped_input() -> None:
    _assert_texts(_texts_of(_ComparesBeforeValidation), ["Words from a field type's __eq__"])


class _PlainGetter8:
    """No library `__getattr__` behind it, so only the attribute rule reads the getter."""

    @property
    def loud(self) -> str:
        raise AssertionError("Words from a plain class's getter")

    def check(self) -> str:
        return self.loud


class _PlainGetterChild8(_PlainGetter8):
    """A subclass can override what the base's code reads off `self`."""

    @property
    def loud(self) -> str:
        raise AssertionError("Words from an overriding plain getter")


_PLAIN_GETTER = _PlainGetter8()


class _SoloGetter8:
    """No subclass to read the getter through: only the attribute rule does."""

    @property
    def loud(self) -> str:
        raise AssertionError("Words from a solo getter")

    def check(self) -> str:
        return self.loud


_SOLO_GETTER = _SoloGetter8()


def _checks_a_solo_getter() -> object:
    return _SOLO_GETTER.check()


def test_a_getter_read_off_self_is_read() -> None:
    _assert_texts(_probe_texts(_checks_a_solo_getter), ["Words from a solo getter"])


def _reads_a_typed_getter(holder: _PlainGetter8) -> str:
    return holder.loud


def _checks_a_plain_getter() -> object:
    return _PLAIN_GETTER.check()


def _reads_a_plain_getter() -> object:
    return _reads_a_typed_getter(_PLAIN_GETTER)


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(_checks_a_plain_getter, id="off self"),
        pytest.param(_reads_a_plain_getter, id="off a typed value"),
    ],
)
def test_a_plain_classs_getter_is_read(body: Callable[[], object]) -> None:
    _assert_texts(
        _probe_texts(body),
        ["Words from a plain class's getter", "Words from an overriding plain getter"],
    )


def test_a_table_handed_to_an_app_helper_notes_its_items() -> None:
    _assert_texts(_texts_of(_HandsATableToAnAppHelper), ["Words from a table item's __eq__"])


class _TypedBase8:
    def words(self) -> str:
        raise AssertionError("Words from a typed base")


class _MappingSub8(collections.UserDict[str, int], _TypedBase8):
    """An app subclass whose `__eq__` is a library's (Mapping's)."""


def test_a_subclass_with_a_library_dunder_hands_on_a_typed_base() -> None:
    _assert_texts(_fix7c_texts(_t_comparison, _TypedBase8), ["Words from a typed base"])


_FIX8_ROWS: list[tuple[str, type[BaseModel], list[str] | str]] = [
    ("R2-M17 json.dump's writer", _DumpsIntoAnAppWriter, ["Words from a writer"]),
    (
        "R2-M18 deepcopy of a list holding an app object",
        _DeepCopiesAListOfAppObjects,
        ["Words from an item's __deepcopy__"],
    ),
    ("R2-M19 setattr runs a setter", _SetsThroughSetattr, ["Words from a setter setattr runs"]),
    ("H-4 a dataclass's own __eq__", _ComparesDataclasses, ["Words from a field's __eq__"]),
    ("H-4 hasattr runs a getter", _AsksHasattr, ["Words from a getter hasattr runs"]),
    (
        "H-4 an f-string of a model with a computed field",
        _FormatsItselfWithAComputedField,
        ["Words from a computed field"],
    ),
    ("B3 attrgetter's result called", _CallsAnAttrgetter, []),
    (
        "an annotated class adds no refusal",
        _FormatsAnAnnotatedObject,
        ["Words from an annotated class"],
    ),
    ("a library descriptor read off a member", _ReadsAnEnumValue, ["Words from an enum's method"]),
    (
        "a property whose getter a library wrote",
        _ReadsItsFieldsSet,
        ["Words from a model a library getter is handed"],
    ),
    (
        "a class with an app metaclass handed on",
        _FormatsAClassWithAnAppMetaclass,
        ["Words from a handed class's metaclass", "Words from a metaclass method"],
    ),
    ("pydantic building an app model", _BuildsAnAppModel, ["Words from a built model's method"]),
    (
        "a library method on an app object",
        _CallsALibraryMethodOnAnAppObject,
        ["Words from an app list's method"],
    ),
    (
        "a library method bound to an app object",
        _CallsABoundLibraryMethod,
        ["Words from an app list's method"],
    ),
    (
        "a partial binding an app object",
        _CallsAPartialBindingAnAppObject,
        ["Words from an item's __deepcopy__"],
    ),
    (
        "del on a model's field",
        _DeletesAnAttribute,
        ["Words from a model whose field is deleted"],
    ),
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _FIX8_ROWS],
)
def test_each_fix_round_eight_rule_holds(model: type[BaseModel], expected: list[str] | str) -> None:
    _assert_texts(_texts_of(model), expected)


class _Dated8(BaseModel):
    @model_validator(mode="after")
    def _check(self) -> Self:
        return self


class _DatedA8(_Dated8):
    a: int = 0


class _DatedB8(_Dated8):
    b: int = 0


class _Registered8:
    def words(self) -> str:
        raise AssertionError("Words from a registered object")


class _Registry8:
    __registry__ = {"k": _Registered8()}  # noqa: RUF012  # read, never changed


def test_the_class_machinerys_dunders_stay_out_of_a_closure() -> None:
    """pydantic's core schema names the base, which would pull in every sibling."""
    assert _closure({_DatedA8}, []) == [_DatedA8]


class _AnnotatedRegistry8:
    __registry__: ClassVar[dict[str, object]] = {"k": _Registered8()}


@pytest.mark.parametrize("registry", [_Registry8, _AnnotatedRegistry8], ids=["plain", "annotated"])
def test_a_dunder_the_class_body_writes_is_in_the_closure(registry: type) -> None:
    assert _closure({registry}, []) == sorted(
        [_Registered8, registry], key=lambda c: (c.__module__, c.__qualname__)
    )


# Fix 8, ruling E: every language default that calls on into another method, each
# step dispatched to the app's code. Each class has the one method that step reaches,
# and an untouched one: the language's defaults aren't library code, so only a builtin
# (handed the object) reads that one too.


class _Untouched8:
    def untouched(self) -> None:
        raise AssertionError("Words from an untouched method")


class _Formats8(_Untouched8):
    def __format__(self, spec: str) -> str:
        raise AssertionError("Words from __format__")


class _Strs8(_Untouched8):
    def __str__(self) -> str:
        raise AssertionError("Words from __str__")


class _Reprs8(_Untouched8):
    def __repr__(self) -> str:
        raise AssertionError("Words from __repr__")


class _DataGet8:
    def __get__(self, instance: object, owner: type | None = None) -> object:
        raise AssertionError("Words from a data descriptor's __get__")

    def __set__(self, instance: object, value: object) -> None:
        return None


class _HasDataGet8(_Untouched8):
    x = _DataGet8()


class _PlainGet8:
    def __get__(self, instance: object, owner: type | None = None) -> object:
        raise AssertionError("Words from a non-data descriptor's __get__")


class _HasPlainGet8(_Untouched8):
    x = _PlainGet8()


class _Getter8(_Untouched8):
    @property
    def x(self) -> int:
        raise AssertionError("Words from a getter")


class _FallsBack8(_Untouched8):
    @property
    def x(self) -> int:
        raise AttributeError("x")

    def __getattr__(self, name: str) -> object:
        raise AssertionError("Words from __getattr__")


class _Missing8(_Untouched8):
    def __getattr__(self, name: str) -> object:
        raise AssertionError("Words from __getattr__")


class _SetAttr8(_Untouched8):
    def __setattr__(self, name: str, value: object) -> None:
        raise AssertionError("Words from __setattr__")


class _DataSet8:
    def __get__(self, instance: object, owner: type | None = None) -> object:
        return self

    def __set__(self, instance: object, value: object) -> None:
        raise AssertionError("Words from __set__")


class _HasDataSet8(_Untouched8):
    x = _DataSet8()


class _Setter8(_Untouched8):
    @property
    def x(self) -> int:
        return 1

    @x.setter
    def x(self, value: int) -> None:
        raise AssertionError("Words from a setter")


class _DelAttr8(_Untouched8):
    def __delattr__(self, name: str) -> None:
        raise AssertionError("Words from __delattr__")


class _DataDelete8:
    def __get__(self, instance: object, owner: type | None = None) -> object:
        return self

    def __delete__(self, instance: object) -> None:
        raise AssertionError("Words from __delete__")


class _HasDataDelete8(_Untouched8):
    x = _DataDelete8()


class _Deleter8(_Untouched8):
    @property
    def x(self) -> int:
        return 1

    @x.deleter
    def x(self) -> None:
        raise AssertionError("Words from a deleter")


class _Ne8(_Untouched8):
    def __ne__(self, other: object) -> bool:
        raise AssertionError("Words from __ne__")


class _EqOnly8(_Untouched8):
    def __eq__(self, other: object) -> bool:
        raise AssertionError("Words from __eq__")

    __hash__ = None  # pyright: ignore[reportAssignmentType]  # comparable, so unhashable


class _Hash8(_Untouched8):
    def __hash__(self) -> int:
        raise AssertionError("Words from __hash__")


class _Bool8(_Untouched8):
    def __bool__(self) -> bool:
        raise AssertionError("Words from __bool__")


class _Len8(_Untouched8):
    def __len__(self) -> int:
        raise AssertionError("Words from __len__")


class _Iter8(_Untouched8):
    def __iter__(self) -> Iterator[object]:
        raise AssertionError("Words from __iter__")


class _GetItem8(_Untouched8):
    def __getitem__(self, index: int) -> object:
        raise AssertionError("Words from __getitem__")


class _Contains8(_Untouched8):
    def __contains__(self, item: object) -> bool:
        raise AssertionError("Words from __contains__")


class _Gt8(_Untouched8):
    def __gt__(self, other: object) -> bool:
        raise AssertionError("Words from the reflected __gt__")


class _RAdd8(_Untouched8):
    def __radd__(self, other: object) -> object:
        raise AssertionError("Words from __radd__")


class _IAdd8(_Untouched8):
    def __iadd__(self, other: object) -> Self:
        raise AssertionError("Words from __iadd__")


class _Missing8Dict(dict[str, int]):
    def __missing__(self, key: str) -> int:
        raise AssertionError("Words from __missing__")

    def untouched(self) -> None:
        raise AssertionError("Words from an untouched method")


class _Enter8(_Untouched8):
    def __enter__(self) -> Self:
        raise AssertionError("Words from __enter__")

    def __exit__(self, *exc: object) -> None:
        return None


class _Exit8(_Untouched8):
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        raise AssertionError("Words from __exit__")


def _t_less_than(cls: Any, value: Any, operand: Any) -> object:
    try:
        return 1 < operand
    except ValueError:
        return value


def _t_add(cls: Any, value: Any, operand: Any) -> object:
    try:
        return 1 + operand
    except ValueError, ArithmeticError:
        return value


def _t_add_in_place(cls: Any, value: Any, operand: Any) -> object:
    try:
        total = operand
        total += 1
    except ValueError, ArithmeticError:
        return value
    return total


def _t_missing_key(cls: Any, value: Any, operand: Any) -> object:
    try:
        return operand["k"]
    except ValueError, KeyError:
        return value


def _t_with(cls: Any, value: Any, operand: Any) -> object:
    try:
        with operand:
            return value
    except ValueError:
        return value


def _t_fstring(cls: Any, value: Any, operand: Any) -> object:
    try:
        return f"{operand}"
    except ValueError:
        return value


def _t_str(cls: Any, value: Any, operand: Any) -> object:
    try:
        return str(operand)
    except ValueError:
        return value


def _t_format(cls: Any, value: Any, operand: Any) -> object:
    try:
        return format(operand)
    except ValueError:
        return value


def _t_read_x(cls: Any, value: Any, operand: Any) -> object:
    try:
        return operand.x
    except ValueError:
        return value


def _t_store_x(cls: Any, value: Any, operand: Any) -> object:
    try:
        operand.x = 1
    except ValueError:
        return value
    return value


def _t_delete_x(cls: Any, value: Any, operand: Any) -> object:
    try:
        del operand.x
    except ValueError:
        return value
    return value


def _t_not_equal(cls: Any, value: Any, operand: Any) -> object:
    try:
        return operand != 1
    except ValueError:
        return value


def _t_hash(cls: Any, value: Any, operand: Any) -> object:
    try:
        return hash(operand)
    except ValueError:
        return value


def _t_set_member(cls: Any, value: Any, operand: Any) -> object:
    try:
        return {operand}
    except ValueError:
        return value


def _t_truth(cls: Any, value: Any, operand: Any) -> object:
    try:
        if operand:
            return value
    except ValueError:
        return value
    return value


def _t_loop(cls: Any, value: Any, operand: Any) -> object:
    try:
        for _ in operand:
            return value
    except ValueError:
        return value
    return value


def _t_contains(cls: Any, value: Any, operand: Any) -> object:
    try:
        return 1 in operand
    except ValueError:
        return value


_UNTOUCHED = "Words from an untouched method"

#: Each step of each language default (its row's name), the app class whose one
#: method that step reaches, and the words it has to read.
_LANGUAGE_CHAINS: dict[str, tuple[Callable[..., object], type, list[str]]] = {
    "text: an f-string runs __format__": (_t_fstring, _Formats8, ["Words from __format__"]),
    "text: an f-string falls back on __str__": (_t_fstring, _Strs8, ["Words from __str__"]),
    "text: an f-string falls back on __repr__": (_t_fstring, _Reprs8, ["Words from __repr__"]),
    "text: str() runs __str__": (_t_str, _Strs8, ["Words from __str__", _UNTOUCHED]),
    "text: str() falls back on __repr__": (_t_str, _Reprs8, ["Words from __repr__", _UNTOUCHED]),
    "text: format() runs __format__": (_t_format, _Formats8, ["Words from __format__", _UNTOUCHED]),
    "read: a data descriptor's __get__": (
        _t_read_x,
        _HasDataGet8,
        ["Words from a data descriptor's __get__"],
    ),
    "read: a non-data descriptor's __get__": (
        _t_read_x,
        _HasPlainGet8,
        ["Words from a non-data descriptor's __get__"],
    ),
    "read: a property's getter": (_t_read_x, _Getter8, ["Words from a getter"]),
    "read: __getattr__ after a getter's AttributeError": (
        _t_read_x,
        _FallsBack8,
        ["Words from __getattr__"],
    ),
    "read: __getattr__ for a missing attribute": (
        _t_read_x,
        _Missing8,
        ["Words from __getattr__"],
    ),
    "set: __setattr__": (_t_store_x, _SetAttr8, ["Words from __setattr__"]),
    "set: a data descriptor's __set__": (_t_store_x, _HasDataSet8, ["Words from __set__"]),
    "set: a property's setter": (_t_store_x, _Setter8, ["Words from a setter"]),
    "delete: __delattr__": (_t_delete_x, _DelAttr8, ["Words from __delattr__"]),
    "delete: a data descriptor's __delete__": (
        _t_delete_x,
        _HasDataDelete8,
        ["Words from __delete__"],
    ),
    "delete: a property's deleter": (_t_delete_x, _Deleter8, ["Words from a deleter"]),
    "!= runs __ne__": (_t_not_equal, _Ne8, ["Words from __ne__"]),
    "!= falls back on __eq__": (_t_not_equal, _EqOnly8, ["Words from __eq__"]),
    "hash() runs __hash__": (_t_hash, _Hash8, ["Words from __hash__", _UNTOUCHED]),
    "a set member's __hash__": (_t_set_member, _Hash8, ["Words from __hash__"]),
    "a dict key's __hash__": (_t_literal_key, _Hash8, ["Words from __hash__"]),
    "truth runs __bool__": (_t_truth, _Bool8, ["Words from __bool__"]),
    "truth falls back on __len__": (_t_truth, _Len8, ["Words from __len__"]),
    "a loop runs __iter__": (_t_loop, _Iter8, ["Words from __iter__"]),
    "a loop falls back on __getitem__": (_t_loop, _GetItem8, ["Words from __getitem__"]),
    "in runs __contains__": (_t_contains, _Contains8, ["Words from __contains__"]),
    "in falls back on __iter__": (_t_contains, _Iter8, ["Words from __iter__"]),
    "in falls back on __getitem__": (_t_contains, _GetItem8, ["Words from __getitem__"]),
    "< falls back on the reflected __gt__": (
        _t_less_than,
        _Gt8,
        ["Words from the reflected __gt__"],
    ),
    "+ falls back on __radd__": (_t_add, _RAdd8, ["Words from __radd__"]),
    "+= runs __iadd__": (_t_add_in_place, _IAdd8, ["Words from __iadd__"]),
    # dict's own __getitem__ (a builtin type's) is handed the object, so every method is read.
    "a dict subclass's subscript falls back on __missing__": (
        _t_missing_key,
        _Missing8Dict,
        ["Words from __missing__", _UNTOUCHED],
    ),
    "with runs __enter__": (_t_with, _Enter8, ["Words from __enter__"]),
    "with runs __exit__": (_t_with, _Exit8, ["Words from __exit__"]),
}


@pytest.mark.parametrize("chain", list(_LANGUAGE_CHAINS))
def test_every_language_default_reaches_the_apps_code(chain: str) -> None:
    template, operand, expected = _LANGUAGE_CHAINS[chain]
    _assert_texts(_fix7c_texts(template, operand), expected)


@pytest.mark.parametrize("operand", [str, int, None], ids=["a str", "an int", "untyped"])
@pytest.mark.parametrize("chain", list(_LANGUAGE_CHAINS))
def test_every_language_default_leaves_other_operands_alone(
    chain: str, operand: type | None
) -> None:
    template, _, _ = _LANGUAGE_CHAINS[chain]
    assert _fix7c_texts(template, operand) == []


class _CallsBack8(type):
    def __call__(cls, *args: object, **kwargs: object) -> object:
        raise AssertionError("Words from a metaclass __call__")


class _BuiltByAMetaclass8(metaclass=_CallsBack8):
    pass


class _New8:
    def __new__(cls) -> Self:
        raise AssertionError("Words from __new__")


class _Init8:
    def __init__(self) -> None:
        raise AssertionError("Words from __init__")


class _ClassGetItem8:
    def __class_getitem__(cls, item: object) -> object:
        raise AssertionError("Words from __class_getitem__")


def _subscripts_a_class(cls: Any, value: Any, operand: Any) -> object:
    try:
        return _ClassGetItem8[int]
    except ValueError:
        return value


def _builds_through_a_metaclass(cls: Any, value: Any, operand: Any) -> object:
    try:
        return _BuiltByAMetaclass8()
    except ValueError:
        return value


def _builds_through_new(cls: Any, value: Any, operand: Any) -> object:
    try:
        return _New8()
    except ValueError:
        return value


def _builds_through_init(cls: Any, value: Any, operand: Any) -> object:
    try:
        return _Init8()
    except ValueError:
        return value


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        pytest.param(
            _builds_through_a_metaclass, "Words from a metaclass __call__", id="metaclass"
        ),
        pytest.param(_builds_through_new, "Words from __new__", id="__new__"),
        pytest.param(_builds_through_init, "Words from __init__", id="__init__"),
        pytest.param(_subscripts_a_class, "Words from __class_getitem__", id="__class_getitem__"),
    ],
)
def test_building_an_app_class_reaches_each_step(
    template: Callable[..., object], expected: str
) -> None:
    """`X(...)`: the metaclass `__call__`, then `__new__`, then `__init__`; and `X[...]`
    on a class: `__class_getitem__`."""
    _assert_texts(_fix7c_texts(template, None), [expected])


# Fix 8: what the over-read can't reach. An untyped value has no closure, so what a
# builtin, a container method or syntax calls on one is read on every candidate (the
# tables `_BUILTIN_DUNDERS`, `_BUILTIN_METHOD_DUNDERS`, `_DOTTED_DUNDERS` and the
# syntax rules); a class is a candidate here because the probe names it.


def _any_value():  # noqa: ANN202  # no hint on purpose: the sweep can't type what it returns
    return json.loads("null")


class _CandEq8:
    def __eq__(self, other: object) -> bool:
        raise AssertionError("Words from a candidate's __eq__")

    __hash__ = None  # pyright: ignore[reportAssignmentType]  # comparable, so unhashable


class _CandHash8:
    def __hash__(self) -> int:
        raise AssertionError("Words from a candidate's __hash__")


class _CandOrder8:
    def __lt__(self, other: object) -> bool:
        raise AssertionError("Words from a candidate's __lt__")


class _CandText8:
    def __format__(self, spec: str) -> str:
        raise AssertionError("Words from a candidate's __format__")


class _CandIndex8:
    def __index__(self) -> int:
        raise AssertionError("Words from a candidate's __index__")


class _CandLength8:
    def __len__(self) -> int:
        raise AssertionError("Words from a candidate's __len__")


class _CandLengthHint8:
    def __length_hint__(self) -> int:
        raise AssertionError("Words from a candidate's __length_hint__")


class _CandMissing8(dict[str, int]):
    def __missing__(self, key: str) -> int:
        raise AssertionError("Words from a candidate's __missing__")


class _CandPicker8:
    def pick(self, value: str) -> str:
        raise AssertionError("Words from a candidate's pick")


def _u_list_index() -> object:
    seen = _CandEq8
    try:
        items: list[object] = [1]
        return items.index(_any_value()), seen
    except ValueError:
        return None


def _u_list_sort() -> object:
    seen = _CandOrder8
    try:
        items: list[object] = [_any_value()]
        items.sort()  # pyright: ignore[reportCallIssue]  # the shape under test
    except ValueError:
        return None
    return seen


def _u_dict_get(table: dict[object, int]) -> object:
    seen = _CandHash8  # (building the table would hash too, so it's handed in)
    try:
        return table.get(_any_value()), seen
    except ValueError:
        return None


def _u_str_format() -> object:
    seen = _CandText8
    try:
        return "{0}".format(_any_value()), seen  # noqa: UP030, UP032  # the shape under test
    except ValueError:
        return None


def _u_str_method(value: str) -> object:
    seen = _CandIndex8
    try:
        return value.startswith(_any_value()), seen
    except ValueError:
        return None


def _u_untyped_receiver() -> object:
    seen = _CandHash8
    try:
        bag = _any_value()
        bag.add(_any_value())
    except ValueError:
        return None
    return seen


def _u_len() -> object:
    seen = _CandLength8
    try:
        return len(_any_value()), seen
    except ValueError:
        return None


def _u_sorted() -> object:
    seen = _CandOrder8
    try:
        return sorted(_any_value()), seen
    except ValueError:
        return None


def _u_list_of() -> object:
    seen = _CandLengthHint8
    try:
        return list(_any_value()), seen
    except ValueError:
        return None


def _u_missing_key() -> object:
    seen = _CandMissing8
    try:
        return _any_value()["k"], seen
    except ValueError, KeyError:
        return None


def _u_locals_method(value: list[str]) -> object:
    seen = _CandPicker8
    picker = _make_a_picker()
    try:
        return sorted(value, key=picker.pick), seen
    except ValueError:
        return None


def _u_getattr_with_a_default() -> object:
    seen = _TwoProps8
    try:
        return getattr(_any_value(), "loud", None), seen
    except ValueError:
        return None


_LOUD_NAMES = ("loud",)


def _u_getattr_with_a_module_name() -> object:
    seen = _TwoProps8
    try:
        return getattr(_any_value(), _LOUD_NAME), seen
    except ValueError:
        return None


def _u_getattr_with_a_name_bound_twice() -> object:
    seen = _TwoProps8
    thing = _any_value()
    try:
        for name in _LOUD_NAMES:
            getattr(thing, name)
        if thing:
            name = _any_value()  # bound again, deeper than the loop
        return getattr(thing, name), seen  # pyright: ignore[reportPossiblyUnboundVariable]  # the shape under test
    except ValueError:
        return None


_U_ROWS: list[tuple[str, Callable[..., object], list[str]]] = [
    ("list.index: __eq__", _u_list_index, ["Words from a candidate's __eq__"]),
    ("list.sort: the ordering", _u_list_sort, ["Words from a candidate's __lt__"]),
    ("dict.get: __hash__", _u_dict_get, ["Words from a candidate's __hash__"]),
    ("str.format: __format__", _u_str_format, ["Words from a candidate's __format__"]),
    ("a str method: __index__", _u_str_method, ["Words from a candidate's __index__"]),
    (
        "an untyped receiver's .add: __hash__",
        _u_untyped_receiver,
        ["Words from a candidate's __hash__"],
    ),
    ("len(): __len__", _u_len, ["Words from a candidate's __len__"]),
    ("sorted(): the ordering", _u_sorted, ["Words from a candidate's __lt__"]),
    ("list(): __length_hint__", _u_list_of, ["Words from a candidate's __length_hint__"]),
    ("a subscript: __missing__", _u_missing_key, ["Words from a candidate's __missing__"]),
    # The picker `_make_a_picker` builds is a candidate too.
    (
        "an untyped local's method handed on",
        _u_locals_method,
        ["Words from a candidate's pick", "Words from a picker"],
    ),
    ("getattr with a default", _u_getattr_with_a_default, ["Words from the named getter"]),
    (
        "getattr with a module-level name",
        _u_getattr_with_a_module_name,
        ["Words from the named getter"],
    ),
    (
        "getattr with a name bound twice reads any property",
        _u_getattr_with_a_name_bound_twice,
        ["Words from the named getter", "Words from an unnamed getter"],
    ),
]


@pytest.mark.parametrize(
    ("probe", "expected"),
    [pytest.param(probe, expected, id=row) for row, probe, expected in _U_ROWS],
)
def test_an_untyped_value_reads_what_every_candidate_runs(
    probe: Callable[..., object], expected: list[str]
) -> None:
    _assert_texts(_probe_texts(probe), expected)


# Typing a value through syntax: what a typed operand's class runs is read only if
# the class is noted, here through a model field read off a typed holder.


class _PartEq8:
    def __eq__(self, other: object) -> bool:
        raise AssertionError("Words from a field value's __eq__")

    __hash__ = None  # pyright: ignore[reportAssignmentType]  # comparable, so unhashable


class _HoldsAPart8(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    part: _PartEq8 | None = None


def _compares_a_held_part(holder: _HoldsAPart8) -> object:
    try:
        return holder.part == 1
    except ValueError:
        return None


def test_a_field_value_read_off_a_typed_holder_is_noted() -> None:
    _assert_texts(_probe_texts(_compares_a_held_part), ["Words from a field value's __eq__"])


class _BoolMeta8(type):
    def __bool__(cls) -> bool:
        raise AssertionError("Words from a metaclass's __bool__")


class _MetaBooled8(metaclass=_BoolMeta8):
    pass


def _tests_a_class_parameter(kind: type[_MetaBooled8]) -> object:
    try:
        if kind:
            return kind
    except ValueError:
        return None
    return None


def test_a_class_used_as_a_value_runs_its_metaclass() -> None:
    """A class named by a hint is a candidate, and so is its metaclass."""
    _assert_texts(_probe_texts(_tests_a_class_parameter), ["Words from a metaclass's __bool__"])


# Mentioned callables: the table a method is read off, and an object built right in
# the call, are read even when the call is app code (which hands nothing on).


class _CallsBackA8:
    def __call__(self, value: str) -> str:
        raise AssertionError("Words from a conditional receiver's object")

    def check(self, value: str) -> str:
        return value


class _CallsBackB8:
    def __call__(self, value: str) -> str:
        raise AssertionError("Words from a conditional receiver's object")

    def check(self, value: str) -> str:
        return value


_CALLS_BACK_A = _CallsBackA8()
_CALLS_BACK_B = _CallsBackB8()


class _Keyer8:
    def __call__(self, value: str) -> str:
        raise AssertionError("Words from a key built in the call")


class _Picks8:
    def pick(self, value: str) -> str:
        raise AssertionError("Words from an own table's entry")


class _OwnLookup8(dict[str, _Picks8]):
    """Its own `__getitem__`, so the subscript hands nothing to library code."""

    def __getitem__(self, key: str) -> _Picks8:
        return dict.get(self, key) or _Picks8()


_OWN_TABLE = _OwnLookup8(a=_Picks8())


def _keeps(value: object) -> object:
    return value


def _mentions_a_conditional_receiver(flag: bool) -> object:
    return _keeps((_CALLS_BACK_A if flag else _CALLS_BACK_B).check)


def _mentions_an_object_built_in_place() -> object:
    return _keeps(_Keyer8())


def _mentions_an_own_tables_entry() -> object:
    return _keeps(_OWN_TABLE["a"].pick)


@pytest.mark.parametrize(
    ("probe", "expected"),
    [
        pytest.param(
            _mentions_a_conditional_receiver,
            ["Words from a conditional receiver's object"],
            id="what a method is read off",
        ),
        pytest.param(
            _mentions_an_object_built_in_place,
            ["Words from a key built in the call"],
            id="an object built in place",
        ),
        pytest.param(
            _mentions_an_own_tables_entry,
            ["Words from an own table's entry"],
            id="a table's entry",
        ),
    ],
)
def test_a_mention_handed_to_app_code_is_read(
    probe: Callable[..., object], expected: list[str]
) -> None:
    _assert_texts(_probe_texts(probe), expected)


# What the over-read starts from and stops at.


class _Iterable8:
    def __iter__(self) -> Iterator[str]:
        return iter(())

    def words(self) -> str:
        raise AssertionError("Words from a splatted object")


def _splats_a_typed_name(items: list[_Copyable]) -> None:
    try:
        pprint.pformat(*items)  # pyright: ignore[reportArgumentType]  # the shape under test
    except ValueError:
        return


def _formats_a_box_item(box: _Box8[_Part8Model]) -> None:
    try:
        pprint.pformat(box.item)
    except ValueError:
        return


class _AppPath8(PurePosixPath):
    def words(self) -> str:
        raise AssertionError("Words from an app path")


def _reads_a_library_property(path: _AppPath8) -> object:
    return path.name


class _AppHandler8(logging.Handler):
    def words(self) -> str:
        raise AssertionError("Words from an app handler")


def _sets_a_library_property(handler: _AppHandler8) -> None:
    handler.name = "x"


@pytest.mark.parametrize(
    ("probe", "expected"),
    [
        pytest.param(_splats_a_typed_name, _COPY_FAMILY, id="a splat's items"),
        pytest.param(_formats_a_box_item, ["Words from a part model"], id="a generic field"),
        pytest.param(_reads_a_library_property, ["Words from an app path"], id="a library getter"),
        pytest.param(
            _sets_a_library_property, ["Words from an app handler"], id="a library setter"
        ),
    ],
)
def test_where_the_over_read_starts(probe: Callable[..., object], expected: list[str]) -> None:
    _assert_texts(_probe_texts(probe), expected)


class _Secret8(BaseModel):
    """pydantic keeps a private attribute out of the instance dict, so reading one goes
    through its `__getattr__`, which is handed the model."""

    _secret: int = PrivateAttr(default=0)

    @model_validator(mode="after")
    def _rule(self) -> Self:
        if self._secret:
            return self
        return self

    def words(self) -> str:
        raise AssertionError("Words from a model a private read hands on")


class _ReadsAClassConstant(BaseModel):
    """A class constant is found at once, so pydantic's `__getattr__` never runs."""

    LIMIT: ClassVar[int] = 3

    @model_validator(mode="after")
    def _rule(self) -> Self:
        if self.LIMIT > 1:
            return self
        return self

    def words(self) -> str:
        raise AssertionError("Words nobody calls")


class _NamesItsModelOddly(BaseModel):
    """A model validator's parameter isn't a field's value, whatever it's called."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    part: _Writer8 | None = None

    @model_validator(mode="after")
    def _rule(model):  # noqa: ANN001, ANN202, N805  # untyped on purpose: the shape under test
        try:
            json.dumps(model)
        except ValueError, TypeError:
            return model
        return model


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        # pydantic writes a `model_post_init` for a private attribute: refused as ever.
        pytest.param(
            _Secret8,
            [
                "<unreadable model_post_init on _Secret8>",
                "Words from a model a private read hands on",
            ],
            id="a private read",
        ),
        pytest.param(_ReadsAClassConstant, [], id="a class constant"),
        pytest.param(_NamesItsModelOddly, [], id="an oddly named model parameter"),
    ],
)
def test_when_pydantic_is_handed_the_model(model: type[BaseModel], expected: list[str]) -> None:
    _assert_texts(_texts_of(model), expected)


# Fix 9, ruling 4 (R2-M23): what a partial binds is handed on whatever it calls.


class _Iterable9:
    def __iter__(self) -> Iterator[object]:
        raise AssertionError("Words from a bound iterable's __iter__")


_ITERABLE = _Iterable9()


def _takes_anything(value: object) -> object:
    return value


_COUNTS_IT = functools.partial(collections.Counter, _ITERABLE)
_APP_CALLABLE_GETS_IT = functools.partial(_takes_anything, _ITERABLE)
_LIBRARY_FUNCTION_GETS_IT = functools.partial(copy.copy, _ITERABLE)
_BUILTIN_GETS_IT = functools.partial(iter, _ITERABLE)


def _calls_a_partial_of_a_library_class() -> object:
    try:
        return _COUNTS_IT()
    except ValueError:
        return None


def _calls_a_partial_of_app_code() -> object:
    return _APP_CALLABLE_GETS_IT()


def _calls_a_partial_of_a_library_function() -> object:
    try:
        return _LIBRARY_FUNCTION_GETS_IT()
    except ValueError:
        return None


def _calls_a_partial_of_a_builtin() -> object:
    try:
        return _BUILTIN_GETS_IT()
    except ValueError:
        return None


@pytest.mark.parametrize(
    "probe",
    [
        pytest.param(_calls_a_partial_of_a_library_class, id="R2-M23 a library class"),
        pytest.param(_calls_a_partial_of_app_code, id="app code"),
        pytest.param(_calls_a_partial_of_a_library_function, id="a library function"),
        pytest.param(_calls_a_partial_of_a_builtin, id="a builtin"),
    ],
)
def test_a_partials_bound_values_are_handed_on_every_branch(probe: Callable[..., object]) -> None:
    _assert_texts(_probe_texts(probe), ["Words from a bound iterable's __iter__"])


# Rulings 5 and 8 (R2-M24, J-4): the closure walk has no depth limit and looks into
# any mapping or collection, and an app object's or a `SimpleNamespace`'s attributes.


class _Inner9:
    def __eq__(self, other: object) -> bool:
        raise AssertionError("Words from an inner object's __eq__")

    def __deepcopy__(self, memo: object) -> Self:
        raise AssertionError("Words from a deep item's __deepcopy__")

    __hash__ = None  # pyright: ignore[reportAssignmentType]  # comparable, so unhashable


def _nested(levels: int) -> list[object]:
    value: list[object] = [_Inner9()]
    for _ in range(levels):
        value = [value]
    return value


_DEEP = _nested(40)
_LOOP: list[object] = [_Inner9()]
_LOOP.append(_LOOP)
_DEQUE: collections.deque[object] = collections.deque([_Inner9()])
_PROXY = types.MappingProxyType({"a": _Inner9()})
_NAMESPACE = types.SimpleNamespace(item=_Inner9())


class _Slotted9:
    __slots__ = ("item",)

    def __init__(self) -> None:
        self.item = _Inner9()


_SLOTTED = _Slotted9()
_GENERATOR = (item for item in [_Inner9()])
_INNER_WORDS = ["Words from a deep item's __deepcopy__", "Words from an inner object's __eq__"]


def _deep_copies_a_deep_list() -> object:
    try:
        return copy.deepcopy(_DEEP)
    except ValueError:
        return None


def _deep_copies_a_loop() -> object:
    try:
        return copy.deepcopy(_LOOP)
    except ValueError:
        return None


def _looks_in_a_deque(value: str) -> object:
    try:
        return value in _DEQUE
    except ValueError:
        return None


def _looks_in_a_proxys_values(value: str) -> object:
    try:
        return value in _PROXY.values()
    except ValueError:
        return None


def _compares_a_proxy_item(value: str) -> object:
    try:
        return _PROXY["a"] == value
    except ValueError:
        return None


def _counts_in_a_deque(value: str) -> object:
    try:
        return _DEQUE.count(value)
    except ValueError:
        return None


def _formats_a_namespace() -> object:
    try:
        return pprint.pformat(_NAMESPACE)
    except ValueError:
        return None


def _formats_a_slotted_object() -> object:
    try:
        return pprint.pformat(_SLOTTED)
    except ValueError:
        return None


def _formats_a_generator() -> object:
    try:
        return pprint.pformat(_GENERATOR)
    except ValueError:
        return None


@pytest.mark.parametrize(
    "probe",
    [
        pytest.param(_deep_copies_a_deep_list, id="R2-M24 a list 40 deep"),
        pytest.param(_deep_copies_a_loop, id="a list that holds itself"),
        pytest.param(_looks_in_a_deque, id="Y01 in a deque"),
        pytest.param(_looks_in_a_proxys_values, id="Y02 in a mapping proxy's values"),
        pytest.param(_compares_a_proxy_item, id="Y03 a mapping proxy's item"),
        pytest.param(_counts_in_a_deque, id="Y14 a deque's count"),
        pytest.param(_formats_a_namespace, id="a SimpleNamespace's attribute"),
        pytest.param(_formats_a_slotted_object, id="an app object's slot"),
    ],
)
def test_the_closure_walk_reaches_every_held_app_object(probe: Callable[..., object]) -> None:
    _assert_texts(_probe_texts(probe), _INNER_WORDS)


class _HoldsAGenerator9:
    def __init__(self) -> None:
        self.items = (item for item in [_Inner9()])


_HOLDS_A_GENERATOR = _HoldsAGenerator9()


def _hands_a_generator_to_app_code() -> object:
    return _takes_anything(_GENERATOR)


def _formats_an_object_holding_a_generator() -> object:
    try:
        return pprint.pformat(_HOLDS_A_GENERATOR)
    except ValueError:
        return None


@pytest.mark.parametrize(
    "probe",
    [
        pytest.param(_formats_a_generator, id="handed on"),
        pytest.param(_formats_an_object_holding_a_generator, id="held by an app object"),
        pytest.param(_hands_a_generator_to_app_code, id="mentioned in a call to app code"),
    ],
)
def test_a_reached_generator_is_refused(probe: Callable[..., object]) -> None:
    _assert_texts(_probe_texts(probe), "can't be looked into without using it up")


# B5: a library object's own attributes aren't walked. Logging's registry holds every
# logger in the process, and a logger-level filter runs only for records logged
# straight to that logger, not for one a validator's module logger writes.

_B5_LOGGER = logging.getLogger("tests.fix9.b5.validator")


class _LoudFilter9(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        raise AssertionError("Words from a filter on another logger")


_LOUD_FILTER = _LoudFilter9()


class _LogsAWarning9(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _B5_LOGGER.warning("Looked at %s", value)
        return value


def test_b5_an_app_object_only_a_library_object_holds_stays_out() -> None:
    without = sorted(set(_texts_of(_LogsAWarning9)))
    other = logging.getLogger("tests.fix9.b5.other")
    other.addFilter(_LOUD_FILTER)
    try:
        with_filter = sorted(set(_texts_of(_LogsAWarning9)))
    finally:
        other.removeFilter(_LOUD_FILTER)
    assert with_filter == without
    assert "Words from a filter on another logger" not in with_filter


# Ruling 7 (J-3): generated code that runs app code is read.


def _bad_factory() -> str:
    raise AssertionError("Words from a default factory")


@dataclasses.dataclass
class _Record9:
    name: str = dataclasses.field(default_factory=_bad_factory)


class _Modelled9(BaseModel):
    name: str = Field(default_factory=_bad_factory)


@functools.total_ordering
class _Ordered9:
    def __eq__(self, other: object) -> bool:
        return True

    def __lt__(self, other: object) -> bool:
        raise AssertionError("Words from __lt__ through total_ordering")

    __hash__ = None  # pyright: ignore[reportAssignmentType]  # comparable, so unhashable

    def at_least(self, other: object) -> bool:
        try:
            return self.__ge__(other)
        except ValueError:
            return False


_FIRST, _SECOND = _Ordered9(), _Ordered9()


def _builds_a_dataclass() -> object:
    return _Record9()


def _builds_a_model() -> object:
    try:
        return _Modelled9()
    except ValueError:
        return None


def _compares_through_total_ordering() -> object:
    return _FIRST >= _SECOND


def _calls_a_written_method() -> object:
    try:
        return _FIRST.__ge__(_SECOND)
    except ValueError:
        return None


def _calls_a_written_method_off_the_class() -> object:
    try:
        return _Ordered9.__ge__(1, 2)  # pyright: ignore[reportArgumentType]  # the shape under test
    except ValueError:
        return None


def _calls_a_written_method_off_self() -> object:
    return _FIRST.at_least(_SECOND)


@pytest.mark.parametrize(
    ("probe", "expected"),
    [
        pytest.param(_builds_a_dataclass, ["Words from a default factory"], id="Y06 a dataclass"),
        pytest.param(_builds_a_model, ["Words from a default factory"], id="a pydantic model"),
        pytest.param(
            _compares_through_total_ordering,
            ["Words from __lt__ through total_ordering"],
            id="Y09 syntax",
        ),
        pytest.param(
            _calls_a_written_method,
            ["Words from __lt__ through total_ordering"],
            id="a method call",
        ),
        pytest.param(
            _calls_a_written_method_off_the_class,
            ["Words from __lt__ through total_ordering"],
            id="off the class",
        ),
        pytest.param(
            _calls_a_written_method_off_self,
            ["Words from __lt__ through total_ordering"],
            id="off self",
        ),
    ],
)
def test_generated_code_that_runs_app_code_is_read(
    probe: Callable[..., object], expected: list[str]
) -> None:
    _assert_texts(_probe_texts(probe), expected)


# Ruling 5: every loop or recursion the sweep reaches, and why it ends. None stops at
# a depth or an item count: a value or type walk keeps a visited set, a walk over
# source ends with the source, and a followed name chain keeps the names it followed.

_WALKS: dict[str, tuple[str, ...]] = {
    "values, visited by id": (
        "_object_classes",
        "_Context.note",
        "_Walker.invoke_all",
    ),
    "types, visited (classes or ids)": (
        "_closure",
        "_hint_classes",
        "_subclasses",
        "_Context.candidates",
        "_Context.note_hint",
        "_input_classes",
        "_nested_models",
        "_serializes",
        "_forward_names",
        "_hint_types",
        "_typed_arms",
        "_typed_parts",
        "_defined",
    ),
    "asks, settled once each (ctx.done)": ("_Context.settle",),
    "source, read once per function and class (ctx.seen)": (
        "_raised_texts",
        "_Walker.__init__",
        "_Walker.run",
        "_Walker.read",
        "_constructor_texts",
        "_init_texts",
        "_one_init_texts",
        "_method_texts",
    ),
    "one function's source, every node once": (
        "_Walker.statement",
        "_Walker.body",
        "_Walker.expr",
        "_Walker.truth",
        "_Walker.bind",
        "_Walker.raised",
        "_Walker.call",
        "_Walker.mentions",
        "_Walker.attribute",
        "_Walker.formatted",
        "_Walker.operator",
        "_Walker.dunders",
        "_Walker.syntax_hands",
        "_Walker.received",
        "_Walker.method",
        "_Walker.foreign",
        "_Walker.call_local",
        "_Walker.invoke",
        "_Walker.construct",
        "_Walker.builtin",
        "_Walker.read_called",
        "_Walker.read_bound",
        "_Walker.plain_read",
        "_Walker.read_attribute",
        "_Walker.library_descriptor",
        "_Walker.falls_back",
        "_Walker.data_descriptor",
        "_Walker.every_property",
        "_Walker.chained_super",
        "_Walker.callees",
        "_Walker.having",
        "_Walker.unpacks",
        "_Walker.dated",
        "_Walker.dated_and_untyped",
        "_Walker.int_value",
        "_Walker.fixed",
        "_Walker.static",
        "_Walker.lookup",
        "_Walker.statics",
        "_Walker.type_expression",
        "_Walker.followed",
        "_Walker.possible_strings",
        "_mention_walk",
        "_eager",
        "_called",
        "_foreign_call",
        "_exception_class",
        "_caught_types",
        "_resolved_types",
        "_call_texts",
        "_arguments",
        "_with_bound",
        "_bound_value",
        "_body_writes",
        "_own_code",
    ),
    "a name chain, the names followed kept": (
        "_Walker.held",
        "_Walker.mentioned",
        "_Walker.types_of",
        "_Walker.receiver_types",
        "_Walker.call_hint",
        "_Walker.timedelta_like",
        "_Walker.assigned",
        "_message_texts",
        "_assigned_parts",
    ),
}


def _reached_walks(path: Path, entries: set[str]) -> set[str]:
    """Every function the checker reaches from its entry points that loops with `while`
    or calls back into itself, directly or through others. A call through an attribute
    is matched by name to every method of that name (over, never under)."""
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


def test_every_walk_the_sweep_reaches_is_listed_and_none_stops_at_a_count() -> None:
    listed = {name for names in _WALKS.values() for name in names}
    path = Path(__file__)
    found = _reached_walks(path, {"_messages", "_texts_of"})
    assert found - listed == set(), "a walk nobody classified"
    assert listed - found == set(), "a listed walk the sweep no longer reaches"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    defs = {
        f"{cls.name}.{item.name}" if cls is not None else item.name: item
        for cls, item in [
            *((None, n) for n in tree.body if isinstance(n, ast.FunctionDef)),
            *(
                (n, m)
                for n in tree.body
                if isinstance(n, ast.ClassDef)
                for m in n.body
                if isinstance(m, ast.FunctionDef)
            ),
        ]
    }
    assert [name for name in sorted(listed) if _stops_at_a_count(defs[name])] == []


def test_the_value_walks_end_on_a_loop_and_go_any_depth() -> None:
    reasons: list[str] = []
    assert _object_classes(_LOOP, reasons) == {_Inner9}
    assert _object_classes(_DEEP, reasons) == {_Inner9}
    assert reasons == []
    for value in (_LOOP, _DEEP):
        ctx = _Context(set())
        ctx.note(value)
        assert _Inner9 in ctx.classes


class _Picker9:
    def pick(self, value: str) -> str:
        raise AssertionError("Words from a default's table entry")


_PICK_TABLE = {"a": _Picker9()}


def _keeps_a_table_entry_as_a_default(
    value: str, key: Callable[[str], str] = _PICK_TABLE["a"].pick
) -> object:
    return value, key


def test_a_defaults_table_entry_is_read() -> None:
    """A default is only mentioned, never run as an expression here, so the entry a table
    lookup in it names is found by opening the table (`callees`)."""
    _assert_texts(
        _probe_texts(_keeps_a_table_entry_as_a_default), ["Words from a default's table entry"]
    )


def _multiplies_a_looping_name() -> object:
    a = b  # noqa: F821, F823  # pyright: ignore[reportUnboundVariable]  # a loop it can't follow
    b = a  # noqa: F841  # the loop's other half
    return a * 2


def test_a_name_that_loops_back_counts_as_a_span() -> None:
    """Ruling 5: a followed name chain that leads back to itself ends, and counts."""
    _assert_texts(_probe_texts(_multiplies_a_looping_name), "date arithmetic can overflow")


def _raises_a_looping_message() -> None:
    message = text  # noqa: F821, F823  # pyright: ignore[reportUnboundVariable]  # a loop it can't follow
    text = message  # noqa: F841  # the loop's other half
    raise ValueError(message)


def test_a_message_that_loops_back_is_unreadable() -> None:
    _assert_texts(_probe_texts(_raises_a_looping_message), "<unreadable message>")


class _Hook9:
    def __call__(self) -> None:
        raise AssertionError("Words from a hook a decorator set")


class _Hooked9:
    pass


setattr(_Hooked9, "__hook__", _Hook9())  # noqa: B010  # set from outside the body, as a decorator would
_HOOKED = _Hooked9()


def _formats_an_object_with_a_set_hook() -> object:
    try:
        return pprint.pformat(_HOOKED)
    except ValueError:
        return None


def test_a_callable_dunder_set_from_outside_is_in_the_closure() -> None:
    """Ruling 7 (b): only a non-callable dunder the class body doesn't write stays out."""
    _assert_texts(
        _probe_texts(_formats_an_object_with_a_set_hook), ["Words from a hook a decorator set"]
    )
