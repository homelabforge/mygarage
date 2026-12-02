"""A whole-body validator's message is plain words, since the form's banner shows it as is.

A model validator on a request body answers 422 at loc ["body"], and the
frontend puts that message straight into the form's banner. So it can't name
a field the way code does (`due_mileage_km`, `end_date`): the user never sees
those names. This reads every model validator on every JSON request body the
API publishes, wherever the model lives, and checks the text each one can
raise. Anything it can't read fails the test instead of passing quietly.
"""

import ast
import inspect
import re
import sys
import textwrap
from collections.abc import Callable, Iterator
from types import ModuleType
from typing import Any, Self, cast

import pytest
from pydantic import BaseModel, model_validator

from app.main import app
from app.schemas.fuel import FILL_UP_NEEDS_AMOUNT, FILL_UP_NEEDS_READING
from app.schemas.service_visit import LINE_ITEMS_MIXED_UP, LINK_NEEDS_FLAG

#: A code name: lower case words joined by underscores, like `due_date`.
SNAKE_NAME = re.compile(r"\b[a-z]+(?:_[a-z0-9]+)+\b")

#: Code the sweep reads through: the app's, and this file's own probes below.
_FOLLOWED_PREFIXES = ("app.", __name__)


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
    some loaded `app.*` module. A name that resolves to no model fails here.
    """
    named = _published_body_names()
    models: dict[str, type[BaseModel]] = {}
    for module_name, module in list(sys.modules.items()):
        if not module_name.startswith("app."):
            continue
        for name, obj in vars(module).items():
            if name in named and isinstance(obj, type) and issubclass(obj, BaseModel):
                models[name] = obj
    missing = named - set(models)
    assert not missing, f"published body models the sweep can't find: {sorted(missing)}"
    return models


def _own_code(target: object) -> Callable[..., Any] | None:
    """A function the sweep reads through, or None for code it doesn't own."""
    func = getattr(target, "__func__", target)
    if inspect.isfunction(func) and func.__module__.startswith(_FOLLOWED_PREFIXES):
        return func
    return None


def _owned(obj: object) -> bool:
    """Whether a module or class is code the sweep reads through."""
    name = obj.__name__ if isinstance(obj, ModuleType) else getattr(obj, "__module__", "")
    return isinstance(name, str) and name.startswith(_FOLLOWED_PREFIXES)


def _called(
    node: ast.Call, scope: dict[str, object], owner: type
) -> Callable[..., Any] | str | None:
    """What a call reaches: a function to read through, a reason it can't be read, or None.

    Reads through a bare name, `self.x()` / `cls.x()`, `module.func()` and
    `Class.method()`. A call into owned code that can't be resolved comes back
    as a reason, so the sweep fails instead of reading nothing.
    """
    target = node.func
    if isinstance(target, ast.Name):
        return _own_code(scope.get(target.id))
    if not isinstance(target, ast.Attribute):
        return None
    base = target.value
    if isinstance(base, ast.Name) and base.id in ("self", "cls"):
        return _own_code(inspect.getattr_static(owner, target.attr, None))
    if isinstance(base, ast.Name) and isinstance(found := scope.get(base.id), ModuleType | type):
        if not _owned(found):
            return None
        helper = _own_code(
            getattr(found, target.attr, None)
            if isinstance(found, ModuleType)
            else inspect.getattr_static(found, target.attr, None)
        )
        return helper or f"<unreadable call {ast.unparse(target)}>"
    if isinstance(base, ast.Call) and isinstance(base.func, ast.Name) and base.func.id == "super":
        return f"<unreadable call {ast.unparse(target)}>"
    return None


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
    scope = cast("dict[str, object]", getattr(func, "__globals__", {}))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            reached = _called(node, scope, owner)
            if isinstance(reached, str):
                yield reached
            elif reached is not None:
                yield from _raised_texts(reached, owner, seen)
        elif isinstance(node, ast.Assert):
            # An assert's message reaches the banner too ("Assertion failed, ...").
            if node.msg is None:
                yield f"<unreadable assert without a message: {ast.unparse(node.test)}>"
            else:
                yield from _message_texts(node.msg, scope)
        elif isinstance(node, ast.Raise):
            if isinstance(node.exc, ast.Call):
                for arg in node.exc.args:
                    yield from _message_texts(arg, scope)
            else:
                exc = ast.unparse(node.exc) if node.exc is not None else "(re-raise)"
                yield f"<unreadable raise {exc}>"


def _texts_of(model: type[BaseModel]) -> list[str]:
    texts: list[str] = []
    for decorator in model.__pydantic_decorators__.model_validators.values():
        texts.extend(_raised_texts(decorator.func, model, set()))
    return texts


def _messages() -> list[tuple[str, str]]:
    return [
        (name, text) for name, model in sorted(_body_models().items()) for text in _texts_of(model)
    ]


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
    # A body model that lives outside app.schemas (the fuel webhook's).
    assert "WebhookFuelPayload" in models


@pytest.mark.parametrize(("model", "text"), _messages())
def test_a_whole_body_message_names_no_field(model: str, text: str) -> None:
    assert not text.startswith("<unreadable"), f"{model}: {text}"
    assert not SNAKE_NAME.search(text), f"{model} says {text!r}"
    # A filled-in value can't be checked here, and a field name is what it usually is.
    assert "{" not in text, f"{model} fills in a value: {text!r}"


# Probes: throwaway models with every call and raise shape the sweep must
# either read through or refuse. None of them is ever validated.

_THIS = sys.modules[__name__]


def _probe_helper() -> None:
    raise ValueError("Words from a module helper")


class _ProbeTools:
    @staticmethod
    def shout() -> None:
        raise ValueError("Words from another class")


class _ReadThrough(BaseModel):
    """Every shape the sweep reads through."""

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


@pytest.mark.parametrize(
    "model",
    [_RaisesAName, _BareAssert, _CallsSuper, _CallsAMissingHelper],
    ids=lambda m: m.__name__,
)
def test_the_sweep_refuses_what_it_cant_read(model: type[BaseModel]) -> None:
    texts = _texts_of(model)
    assert any(text.startswith("<unreadable") for text in texts), texts
