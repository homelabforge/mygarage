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
import dataclasses
import enum
import functools
import importlib
import inspect
import json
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
    PlainSerializer,
    PlainValidator,
    WrapSerializer,
    WrapValidator,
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
    (`module.Class()`). Anything else (a bare-name class, a method on a value,
    a library call) goes to `_Walker.foreign`, which reads it or judges it.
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
        if issubclass(found, enum.Enum | BaseModel) or is_pydantic_dataclass(found):
            # Built from input, it says "'x' is not a valid Kind" or lists field names.
            return _qualified(found)
        return None  # a plain app class: _raised_texts reads its constructor
    if _own_code(found) is not None:
        # App code nothing read: literals don't make it quiet, since its words go unread.
        return f"<app code it can't follow, {_qualified(found)}>"
    return _qualified(found)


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
            for inner in ast.walk(statement):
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


def _getter(stored: object) -> Callable[..., Any] | None:
    """The app getter a property-like class attribute runs when it's read, or None."""
    if isinstance(stored, property):
        return _own_code(stored.fget)
    if isinstance(stored, functools.cached_property):
        return _own_code(stored.func)
    wrapped = getattr(stored, "wrapped", None)  # pydantic's proxy for a computed field
    if isinstance(wrapped, property | functools.cached_property):
        return _getter(wrapped)
    return None


def _defined(cls: type, name: str, kind: str) -> Iterator[tuple[Callable[..., Any], type]]:
    """The app code a value of `cls` runs for `name`: a method (a dunder too) or a
    property's getter, from every app class up its chain. Library, generated and
    async code is left out: a sync validator never runs an async body."""
    for owner in cls.__mro__:
        if name not in vars(owner) or not _owned(owner):
            continue
        stored = vars(owner)[name]
        if kind == "property":
            code = _getter(stored)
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


def _serializes(model: type) -> bool:
    """Whether dumping a model runs a serializer of the app's."""
    decorators = getattr(model, "__pydantic_decorators__", None)
    if decorators is None:
        return False
    if decorators.field_serializers or decorators.model_serializers:
        return True
    fields = getattr(model, "model_fields", {}).values()
    return any(
        isinstance(part, PlainSerializer | WrapSerializer)
        for field in fields
        for part in [*field.metadata, *_annotation_parts(field.annotation)]
    )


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
        self.asked: set[tuple[str, str]] = set()
        self.done: set[tuple[str, str, type]] = set()
        for root in roots:
            self.note_hint(root)

    def note(self, obj: object, depth: int = 0) -> None:
        """Record the app classes a value is, or holds one level down."""
        if isinstance(obj, type):
            if _owned(obj):
                self.classes.add(obj)
            return
        if isinstance(obj, ModuleType) or inspect.isroutine(obj):
            return
        if _owned(type(obj)):
            self.classes.add(type(obj))
        if depth < 2 and isinstance(obj, dict | list | tuple | set | frozenset):
            items = cast("dict[object, object]", obj).values() if isinstance(obj, dict) else obj
            for item in list(cast("Iterable[object]", items))[:500]:
                self.note(item, depth + 1)

    def note_hint(self, hint: object) -> None:
        """Record the app classes a type hint names, at any depth."""
        if isinstance(hint, TypeAliasType):
            self.note_hint(hint.__value__)
            return
        if isinstance(hint, type):
            self.note(hint)
        for arg in typing.get_args(hint):
            self.note_hint(arg)

    def candidates(self) -> set[type]:
        """The app classes a value can be: every one noted, and their app subclasses."""
        found = set(self.classes)
        queue = list(found)
        while queue:
            for sub in queue.pop().__subclasses__():
                if _owned(sub) and sub not in found:
                    found.add(sub)
                    queue.append(sub)
        return found

    def settle(self) -> list[str]:
        """Read every candidate class's code for every name used on an untyped value."""
        out: list[str] = []
        while True:
            pending = [
                (kind, name, cls)
                for kind, name in sorted(self.asked)
                for cls in sorted(self.candidates(), key=lambda c: c.__qualname__)
                if (kind, name, cls) not in self.done
            ]
            if not pending:
                return out
            for kind, name, cls in pending:
                self.done.add((kind, name, cls))
                for code, owner in _defined(cls, name, kind):
                    out.extend(_raised_texts(code, owner, self))


#: The dunders a piece of syntax calls on a value the sweep can't type.
_TRUTH = ("__bool__", "__len__")
_ITERATION = ("__iter__", "__next__", "__getitem__", "__len__")
_HASH = ("__hash__",)
_TEXT = ("__format__", "__str__", "__repr__")
_COMPARED: dict[type[ast.cmpop], tuple[str, ...]] = {
    ast.Eq: ("__eq__",),
    ast.NotEq: ("__ne__", "__eq__"),
    ast.Lt: ("__lt__", "__gt__"),
    ast.LtE: ("__le__", "__ge__"),
    ast.Gt: ("__gt__", "__lt__"),
    ast.GtE: ("__ge__", "__le__"),
    ast.In: ("__contains__", *_ITERATION),
    ast.NotIn: ("__contains__", *_ITERATION),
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
_BUILTIN_DUNDERS: dict[str, tuple[str, ...]] = {
    "builtins.all": _ITERATION,
    "builtins.any": _ITERATION,
    "builtins.bool": _TRUTH,
    "builtins.dict.fromkeys": (*_ITERATION, *_HASH),
    "builtins.frozenset": (*_ITERATION, *_HASH),
    "builtins.iter": _ITERATION,
    "builtins.len": ("__len__",),
    "builtins.list": _ITERATION,
    "builtins.next": ("__next__",),
    "builtins.set": (*_ITERATION, *_HASH),
    "builtins.str": _TEXT,
    "builtins.sum": (*_ITERATION, "__add__", "__radd__"),
    "builtins.tuple": _ITERATION,
}
#: Builtins that always hand back an int, so a numeric format spec fits what they return.
_INT_BUILTINS = (builtins.ord, builtins.len)


def _hint_types(hint: object) -> list[type] | None:
    """The classes a type hint allows, None dropped, or None when one isn't a class."""
    if isinstance(hint, TypeAliasType):
        return _hint_types(hint.__value__)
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


class _Walker:
    """Reads one function the way the sweep needs it, and fails what it can't read.

    Every statement and expression in the body has a rule here: it's read (a
    call through app code, a message, a dunder or property getter the app
    defines), it's understood to be quiet (a library call on `_QUIET_CALLS`, an
    operator that only raises TypeError), or it's refused with a reason. A
    node with no rule is refused, so a new shape fails until it gets one.
    """

    def __init__(
        self, func: Callable[..., Any], owner: type, ctx: _Context, handler: str | None
    ) -> None:
        self.func = func
        self.owner = owner
        self.ctx = ctx
        self.handler = handler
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
            source = inspect.getsource(self.func)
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
        for hint in self.hints.values():
            self.ctx.note_hint(hint)
        # Decorators, defaults and annotations ran at import; only the body runs on a request.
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
        self.ctx.note_hint(_return_hint(func))
        self.out.extend(_raised_texts(func, owner, self.ctx))

    def dunders(self, names: tuple[str, ...]) -> None:
        """The value could be any app class the read can see, so each one's version
        of these dunders is read once the read is done."""
        self.ctx.asked.update(("method", name) for name in names)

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
            self.dunders(_ITERATION)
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
                    self.dunders(("__delitem__",))
                elif not isinstance(target, ast.Name):
                    self.refuse(target, "a del the sweep doesn't read")
        elif isinstance(node, ast.With):
            for item in node.items:
                self.expr(item.context_expr)
                if item.optional_vars is not None:
                    self.bind(item.optional_vars, None, node)
            self.dunders(("__enter__", "__exit__"))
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
            self.dunders(("__setattr__",))
        elif isinstance(target, ast.Subscript):
            self.expr(target.value)
            self.expr(target.slice)
            self.dunders(("__setitem__",))
        elif isinstance(target, ast.Tuple | ast.List):
            if any(isinstance(item, ast.Starred) for item in target.elts):
                self.refuse(target, "a starred unpacking")
            elif not self.unpacks(value, len(target.elts), each) and not self.catches(
                how, ValueError
            ):
                self.refuse(target, "unpacking it can raise 'too many values to unpack'")
            for item in target.elts:
                self.bind(item, None, how)
        else:
            self.refuse(target, "an assignment target the sweep doesn't read")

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
        self.dunders(_TRUTH)

    def expr(self, node: ast.expr | None, raised: bool = False) -> None:
        if isinstance(node, ast.Name):
            self.static(node)  # a module-level value tells which app classes can turn up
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
                self.dunders(_HASH)
        elif isinstance(node, ast.Starred):
            self.expr(node.value)
            self.dunders(_ITERATION)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if key is None:
                    self.dunders(("keys", "__getitem__"))
                self.expr(key)
                self.expr(value)
            self.dunders(_HASH)
        elif isinstance(node, ast.BoolOp):
            for value in node.values:
                self.truth(value)
        elif isinstance(node, ast.UnaryOp):
            self.expr(node.operand)
            self.dunders(_UNARY[type(node.op)])
        elif isinstance(node, ast.BinOp):
            self.expr(node.left)
            self.expr(node.right)
            self.operator(node.op, node.left, node.right, node)
        elif isinstance(node, ast.Compare):
            self.expr(node.left)
            for op, right in zip(node.ops, node.comparators, strict=True):
                self.expr(right)
                self.dunders(_COMPARED[type(op)])
        elif isinstance(node, ast.IfExp):
            self.truth(node.test)
            self.expr(node.body)
            self.expr(node.orelse)
        elif isinstance(node, ast.Attribute):
            self.attribute(node)
        elif isinstance(node, ast.Subscript):
            self.expr(node.value)
            self.expr(node.slice)
            self.dunders(("__getitem__",))
        elif isinstance(node, ast.Slice):
            self.expr(node.lower)
            self.expr(node.upper)
            self.expr(node.step)
        elif isinstance(node, ast.Call):
            self.call(node, raised)
        elif isinstance(node, ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp):
            for comp in node.generators:
                self.expr(comp.iter)
                self.dunders(_ITERATION)
                self.bind(comp.target, comp.iter, node, each=True)
                for condition in comp.ifs:
                    self.truth(condition)
            if isinstance(node, ast.DictComp):
                self.expr(node.key)
                self.expr(node.value)
            else:
                self.expr(node.elt)
            if isinstance(node, ast.SetComp | ast.DictComp):
                self.dunders(_HASH)
        elif isinstance(node, ast.NamedExpr):
            self.expr(node.value)
        else:
            self.refuse(node, f"a {type(node).__name__} the sweep doesn't read")

    def formatted(self, node: ast.FormattedValue) -> None:
        self.expr(node.value)
        self.dunders(_TEXT)
        spec = node.format_spec
        if spec is None:
            return
        self.expr(spec)
        # A spec meant for another type raises ValueError ("Unknown format code").
        if not self.int_value(node.value) and not self.catches(node, ValueError):
            self.refuse(node.value, "a format spec can raise on a value of another type")

    def int_value(self, node: ast.expr) -> bool:
        """An int literal, or a local bound once by `ord()` or `len()`."""
        if isinstance(node, ast.Constant):
            return isinstance(node.value, int)
        value = self.assigned(node)
        return isinstance(value, ast.Call) and self.static(value.func) in _INT_BUILTINS

    def operator(self, op: ast.operator, left: ast.expr, right: ast.expr, node: ast.AST) -> None:
        name = _OPERATED[type(op)]
        self.dunders((f"__{name}__", f"__r{name}__", f"__i{name}__"))
        if isinstance(op, _PLAIN_OPERATORS):
            # Date arithmetic overflows at the calendar's ends, so a shift has to be fixed.
            for shift, other in ((left, right), (right, left)):
                if self.static(getattr(shift, "func", None)) is timedelta and not (
                    self.fixed(other) and self.fixed(shift)
                ):
                    if not self.catches(node, OverflowError):
                        self.refuse(node, "date arithmetic can overflow on the date it's given")
            return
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
        return False

    def attribute(self, node: ast.Attribute) -> None:
        """An attribute read: a property's getter runs, so the app's are read."""
        receiver = node.value
        self.expr(receiver)
        self.static(node)
        if isinstance(receiver, ast.Name) and receiver.id in ("self", "cls"):
            stored = inspect.getattr_static(self.owner, node.attr, _UNKNOWN)
            if stored is _UNKNOWN:
                if node.attr not in _instance_attributes(self.owner):
                    self.refuse(node, f"it isn't on {self.owner.__name__}")
                return
            code = _getter(stored)
            if code is not None:
                self.read(code, self.owner)
            return
        having = self.having(receiver, node.attr)
        if having:
            for kind, stored in having:
                code = _getter(stored)
                if code is not None:
                    self.read(code, kind)
            return
        # An untyped receiver: it could be any app object with this property.
        self.ctx.asked.add(("property", node.attr))
        self.dunders(("__getattr__", "__getattribute__"))

    # Calls

    def call(self, node: ast.Call, raised: bool) -> None:
        for arg in [*node.args, *(kw.value for kw in node.keywords)]:
            self.expr(arg)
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
        reached = _called(node, self.scope, self.local, self.owner)
        if isinstance(reached, str):
            self.out.append(reached)
        elif reached is not None:
            self.read(reached, self.owner)
        elif not self.catches(node, ValueError):
            self.foreign(node)
        # An exception built anywhere can be raised later (an error factory).
        error = _exception_class(node, self.scope, self.local)
        if error is not None and _reaches_the_banner(error):
            if not raised:
                self.out.extend(_call_texts(node, self.scope, self.bindings))
            self.out.extend(_init_texts(error, self.ctx))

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

    def foreign(self, node: ast.Call) -> None:
        """A call `_called` doesn't follow: an app class's constructor, a method on a
        value it can type, or a library call that has to be on `_QUIET_CALLS`."""
        built = _built_app_class(node, self.scope, self.local)
        if built is not None:
            self.out.extend(_constructor_texts(built, self.ctx))
        func = node.func
        if isinstance(func, ast.Attribute):
            receiver = func.value
            static = self.static(receiver)
            if static is _UNKNOWN or not isinstance(static, ModuleType | type):
                self.method(node, func, receiver)
                return
        name = _foreign_call(node, self.scope, self.local)
        self.judge(name, node, fixed_ok=True)
        if name is not None:
            self.dunders(_BUILTIN_DUNDERS.get(name, ()))

    def method(self, node: ast.Call, func: ast.Attribute, receiver: ast.expr) -> None:
        """A method on a value: read the app's, judge a library's."""
        having = self.having(receiver, func.attr)
        if not having:
            # It could be any app object with this method, or a library one.
            self.ctx.asked.add(("method", func.attr))
            self.judge(_foreign_call(node, self.scope, self.local), node, fixed_ok=False)
            return
        # A module-level value isn't the request's, so literals keep its call fixed.
        fixed = self.statics(receiver) is not None and _fixed_arguments(node)
        for kind, stored in having:
            code = _own_code(getattr(stored, "__func__", stored))
            if code is not None:
                self.read(code, kind)
                continue
            if fixed:
                continue
            definer = next(k for k in kind.__mro__ if func.attr in vars(k))
            qualified = f"{definer.__module__}.{definer.__qualname__}.{func.attr}"
            if qualified == "pydantic.main.BaseModel.model_dump" and _serializes(kind):
                self.refuse(node, f"{kind.__name__} has a serializer of its own")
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
            if isinstance(owner, ModuleType | type):
                return getattr(owner, node.attr, _UNKNOWN)
            stored = inspect.getattr_static(owner, node.attr, _UNKNOWN)
            if stored is _UNKNOWN or hasattr(stored, "__set__") or isinstance(stored, property):
                return _UNKNOWN
            return getattr(owner, node.attr, _UNKNOWN)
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

    def call_hint(self, node: ast.expr | None) -> object:
        """The return hint of the app function a call reaches, when it can be found."""
        if not isinstance(node, ast.Call):
            return None
        func = node.func
        if self.static(func) is typing.cast and node.args:
            return self.type_expression(node.args[0])
        target = self.static(func)
        if target is _UNKNOWN and isinstance(func, ast.Attribute):
            kinds = self.receiver_types(func.value)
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

    def receiver_types(self, node: ast.expr) -> list[type] | None:
        """The classes a value can be, or None when the sweep can't tell."""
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
            return None if value is None else self.receiver_types(value)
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
            return _hint_types(self.call_hint(node))
        if isinstance(node, ast.Attribute):
            kinds = self.receiver_types(node.value)
            if kinds is None or len(kinds) != 1:
                return None
            stored = inspect.getattr_static(kinds[0], node.attr, None)
            getter = stored.fget if isinstance(stored, property) else None
            return _hint_types(_return_hint(getter)) if getter is not None else None
        return None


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
        and not is_pydantic_dataclass(found)
    ):
        return found
    return None


def _constructor_texts(built: type, ctx: _Context) -> Iterator[str]:
    """What building an app class can raise.

    Reads every app `__init__` and `__new__` up the class's chain, a metaclass's
    `__call__`, and a dataclass's `__post_init__` when `dataclasses` wrote its
    `__init__` (with `init=False` its own `__init__` is read instead). One that
    comes from a library base (`class Table(dict)`) can raise in that library's
    words, so it's refused.
    """
    meta_call = vars(type(built)).get("__call__")
    if meta_call is not None and _owned(type(built)):
        code = _own_code(meta_call)
        if code is None:
            yield f"<unreadable {type(built).__name__}.__call__>"
        else:
            yield from _raised_texts(code, type(built), ctx)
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
    "pydantic.main.BaseModel.model_dump": "the model's own validated fields; a model with a "
    "serializer of its own is refused at the call",
    "builtins.frozenset": "TypeError at worst",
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


def _literal_form(node: ast.Call, _tree: ast.AST, _scope: dict[str, object]) -> bool:
    return bool(node.args) and isinstance(node.args[0], ast.Constant)


def _module_path_handle(node: ast.Call, tree: ast.AST, scope: dict[str, object]) -> bool:
    """`json.load(handle)` inside `with SOME_PATH.open(...) as handle`, where SOME_PATH
    is a module-level Path the function doesn't rebind and `handle` is bound only
    there: the app's own data file, not one built from the request."""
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
    local = _local_names(tree)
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
                and opened.func.value.id not in local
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


def _message_texts(
    arg: ast.expr,
    scope: dict[str, object],
    bindings: dict[str, list[ast.AST]] | None = None,
    depth: int = 0,
) -> Iterator[str]:
    """The text an exception's message argument can hold.

    A local name is followed to its one plain assignment; one bound any other
    way (a parameter, a loop) can't be read. A module-level str is read as is.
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
        if depth < 10 and len(how) == 1 and isinstance(how[0], ast.Assign | ast.AnnAssign):
            value = how[0].value
            if value is not None:
                yield from _message_texts(value, scope, bindings, depth + 1)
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
    if _owned(type(error)) and "__call__" in vars(type(error)):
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
    func: Callable[..., Any], owner: type, ctx: _Context, handler: str | None = None
) -> Iterator[str]:
    """The text of everything a validator can raise, read through the code it calls,
    and a reason for every piece of it the sweep can't read (see `_Walker`).

    `handler` is a wrap validator's inner-schema callable, which isn't read here.
    """
    if func in ctx.seen:
        return
    ctx.seen.add(func)
    yield from _Walker(func, owner, ctx, handler).run()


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


def _validator_texts(func: object, mode: str, owner: type[BaseModel]) -> Iterator[str]:
    """What one validator function can say, or why it can't be read."""
    own = _own_code(func)
    if own is None or own.__name__ == "<lambda>":
        yield f"<unreadable validator {func!r}>"
        return
    validator = cast("Callable[..., Any]", func)
    ctx = _Context(_input_classes(owner))
    yield from _raised_texts(validator, owner, ctx, _handler_name(validator, mode))
    yield from ctx.settle()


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


class _BuildsOnALibraryBase(BaseModel):
    x: str = ""

    @field_validator("x")
    @classmethod
    def _rule(cls, value: str) -> str:
        _SlotTable(cast("Any", value))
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


_SHOUTER = _Shouter()


class _CallsAnInstanceMethod(BaseModel):
    @model_validator(mode="after")
    def _rule(self) -> Self:
        _SHOUTER.shout("literal")
        _THIS._SHOUTER.shout("literal")
        return self


#: Call 4, one row per shape: the probe, and the words it says or _REFUSED.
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
    ("chained class construction", _BuildsAnOwnedClass, _REFUSED),
    ("an operator that raises on its value", _DividesByInput, _REFUSED),
    ("date arithmetic on input", _ShiftsADate, _REFUSED),
    ("plain operators", _OperatesQuietly, []),
    ("a constructor from a library base", _BuildsOnALibraryBase, _REFUSED),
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
]


@pytest.mark.parametrize(
    ("model", "expected"),
    [pytest.param(model, expected, id=row) for row, model, expected in _LATENT_ROWS],
)
def test_every_latent_shape_is_read_or_refused(
    model: type[BaseModel], expected: list[str] | str
) -> None:
    texts = _texts_of(model)
    if expected == _REFUSED:
        assert any(text.startswith("<unreadable") for text in texts), texts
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
    x: str = ""

    @model_validator(mode="after")
    def _rule(self) -> Self:
        del self.x
        return self


@pytest.mark.parametrize(
    "model",
    [_DefinesAFunction, _UsesAMatch, _UsesALambda, _FormatsInputWithASpec, _DeletesAnAttribute],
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
