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


def _raised_texts(func: Callable[..., Any]) -> Iterator[str]:
    """The text of every `raise ValueError(...)` in a validator, names resolved."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    scope = cast("dict[str, object]", getattr(func, "__globals__", {}))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)):
            continue
        for arg in node.exc.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                yield arg.value
            elif isinstance(arg, ast.JoinedStr):
                yield "".join(
                    part.value
                    for part in arg.values
                    if isinstance(part, ast.Constant) and isinstance(part.value, str)
                )
            elif isinstance(arg, ast.Name) and isinstance(scope.get(arg.id), str):
                yield cast("str", scope[arg.id])
            else:
                yield f"<unreadable {ast.unparse(arg)}>"


def _messages() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name, model in sorted(_body_models().items()):
        for decorator in model.__pydantic_decorators__.model_validators.values():
            found.extend((name, text) for text in _raised_texts(decorator.func))
    return found


def test_the_sweep_sees_the_validators_it_is_about() -> None:
    """An empty sweep would pass, so pin a few it has to find."""
    models = {name for name, _ in _messages()}
    assert {"ReminderCreate", "InsurancePolicyCreate", "ServiceVisitCreate", "VehicleCreate"} <= (
        models
    )


@pytest.mark.parametrize(("model", "text"), _messages())
def test_a_whole_body_message_names_no_field(model: str, text: str) -> None:
    assert not text.startswith("<unreadable"), f"{model}: {text}"
    assert not SNAKE_NAME.search(text), f"{model} says {text!r}"
