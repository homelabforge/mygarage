"""A body validator's message is plain words, since the form's banner shows it as is.

A model validator on a request body answers 422 at loc ["body"], and one on a
model the body holds (a line item, a policy vehicle's coverage) at that
model's own loc. The frontend puts either message straight into the form's
banner when no field takes it. So it can't name a field the way code does
(`due_mileage_km`, `end_date`): the user never sees those names. This reads
every model validator on every JSON request body the API publishes and on every
model nested in one, wherever the model lives, and checks the message of every
exception each one raises or builds (an error factory too), following the
app code it calls, plus every assert's message. For an app exception with its
own `__init__`, it also reads the message that `__init__` writes (see
`_init_texts`). The probes at the bottom list each shape it reads through and
each one it refuses, which fails the test. `_called` lists the call shapes it
skips.
"""

import ast
import builtins
import importlib
import inspect
import re
import sys
import textwrap
import typing
from collections.abc import Callable, Iterator
from types import ModuleType
from typing import Any, ClassVar, Self, cast

import pytest
from pydantic import BaseModel, model_validator

from app.main import app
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
    """A function the sweep reads through, or None for code it doesn't own."""
    func = getattr(target, "__func__", target)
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
    (`module.Class()`). Skipped without a word: a bare-name class (`Thing()`;
    an exception class's own `__init__` is read by `_init_texts` instead), a
    method on any other local value (`data.get()`), a call on a subscript or another call's result
    (`TABLE[key].method()`, `RULES[kind](self)`, `getattr(self, n)()`), a chain
    through a module-level instance (`module.INSTANCE.method()`), and anything
    rooted outside the app.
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


def _raised_texts(func: Callable[..., Any], owner: type, seen: set[object]) -> Iterator[str]:
    """The text of everything a validator can raise, read through the code it calls."""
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
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            reached = _called(node, scope, local, owner)
            if isinstance(reached, str):
                yield reached
            elif reached is not None:
                yield from _raised_texts(reached, owner, seen)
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


def _annotation_models(annotation: object) -> Iterator[type[BaseModel]]:
    """The models a field's type names, through Optional, list and the like."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        yield annotation
        return
    for arg in typing.get_args(annotation):
        yield from _annotation_models(arg)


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


def _texts_of(model: type[BaseModel]) -> list[str]:
    texts: list[str] = []
    for decorator in model.__pydantic_decorators__.model_validators.values():
        texts.extend(_raised_texts(decorator.func, model, set()))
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


@pytest.mark.parametrize(("model", "text"), _messages())
def test_a_whole_body_message_names_no_field(model: str, text: str) -> None:
    assert not text.startswith("<unreadable"), f"{model}: {text}"
    assert not SNAKE_NAME.search(text), f"{model} says {text!r}"
    # A filled-in value can't be checked here, and a field name is what it usually is.
    assert "{" not in text, f"{model} fills in a value: {text!r}"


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
