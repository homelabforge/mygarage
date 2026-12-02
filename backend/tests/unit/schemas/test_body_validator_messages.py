"""A whole-body validator's message is plain words, since the form's banner shows it as is.

A model validator on a request body answers 422 at loc ["body"], and the
frontend puts that message straight into the form's banner. So it can't name
a field the way code does (`due_mileage_km`, `end_date`): the user never sees
those names. This reads every model validator on every JSON request body the
API publishes and checks the text each one can raise.
"""

import ast
import importlib
import inspect
import pkgutil
import re
import textwrap
from collections.abc import Callable, Iterator
from typing import Any, cast

import pytest
from pydantic import BaseModel

from app import schemas as schema_package
from app.main import app

#: A code name: lower case words joined by underscores, like `due_date`.
SNAKE_NAME = re.compile(r"\b[a-z]+(?:_[a-z0-9]+)+\b")


def _body_models() -> dict[str, type[BaseModel]]:
    """Every BaseModel a published JSON request body refers to, by class name."""
    named: set[str] = set()
    spec = app.openapi()
    for item in spec["paths"].values():
        for operation in item.values():
            content = operation.get("requestBody", {}).get("content", {})
            schema = content.get("application/json", {}).get("schema", {})
            for ref in re.findall(r"#/components/schemas/([A-Za-z0-9_]+)", repr(schema)):
                named.add(ref.removesuffix("-Input"))
    models: dict[str, type[BaseModel]] = {}
    for module in pkgutil.iter_modules(schema_package.__path__):
        loaded = importlib.import_module(f"app.schemas.{module.name}")
        for name, obj in vars(loaded).items():
            if name in named and isinstance(obj, type) and issubclass(obj, BaseModel):
                models[name] = obj
    return models


def _own_code(target: object) -> Callable[..., Any] | None:
    """A function written in this app, which can raise in its turn; None for anything else."""
    func = getattr(target, "__func__", target)
    if inspect.isfunction(func) and func.__module__.startswith("app."):
        return func
    return None


def _called(node: ast.Call, scope: dict[str, object], owner: type) -> Callable[..., Any] | None:
    """The app function a call reaches: a module-level name, or a method on self or cls."""
    target = node.func
    if isinstance(target, ast.Name):
        return _own_code(scope.get(target.id))
    if (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id in ("self", "cls")
    ):
        return _own_code(inspect.getattr_static(owner, target.attr, None))
    return None


def _raised_texts(func: Callable[..., Any], owner: type, seen: set[object]) -> Iterator[str]:
    """The text of every `raise ...(...)` a validator can reach, names resolved.

    Follows calls into the app's own functions and methods, so a validator that
    hands off to a helper (the fuel rule does) is read through the helper.
    """
    if func in seen:
        return
    seen.add(func)
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    scope = cast("dict[str, object]", getattr(func, "__globals__", {}))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            helper = _called(node, scope, owner)
            if helper is not None:
                yield from _raised_texts(helper, owner, seen)
        if not (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)):
            continue
        for arg in node.exc.args:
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


def _messages() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name, model in sorted(_body_models().items()):
        for decorator in model.__pydantic_decorators__.model_validators.values():
            found.extend((name, text) for text in _raised_texts(decorator.func, model, set()))
    return found


def test_the_sweep_sees_the_validators_it_is_about() -> None:
    """An empty sweep would pass, so pin a few it has to find.

    FuelRecordCreate and ServiceLineItemCreate raise only from helpers, so they
    prove the sweep reads through a call.
    """
    models = {name for name, _ in _messages()}
    assert {
        "ReminderCreate",
        "InsurancePolicyCreate",
        "ServiceVisitCreate",
        "VehicleCreate",
        "FuelRecordCreate",
        "ServiceLineItemCreate",
    } <= models


@pytest.mark.parametrize(("model", "text"), _messages())
def test_a_whole_body_message_names_no_field(model: str, text: str) -> None:
    assert not text.startswith("<unreadable"), f"{model}: {text}"
    assert not SNAKE_NAME.search(text), f"{model} says {text!r}"
    # A filled-in value can't be checked here, and a field name is what it usually is.
    assert "{" not in text, f"{model} fills in a value: {text!r}"
