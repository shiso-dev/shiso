"""A module lays its models out like Odoo: `models/` holds one file per model (MOD1 part 4a)."""

import ast
import importlib
import inspect
from pathlib import Path

import pytest
from django.apps import apps
from django.apps.config import AppConfig
from django.conf import settings
from django.db import models

from shiso.modules import Module, load_modules

PLATFORM = Path(__file__).resolve().parent.parent
TESTS = PLATFORM / "tests"


def module_apps() -> list[AppConfig]:
    return [
        c
        for c in apps.get_app_configs()
        if PLATFORM in Path(c.path).parents
        and TESTS not in Path(c.path).parents
        and list(c.get_models())
    ]


def model_files(config: AppConfig) -> list[Path]:
    return sorted(p for p in (Path(config.path) / "models").glob("*.py") if p.name != "__init__.py")


@pytest.mark.parametrize("config", module_apps(), ids=lambda c: c.label)
def test_models_is_a_package(config: AppConfig) -> None:
    assert (Path(config.path) / "models" / "__init__.py").is_file(), f"{config.label}: no models/"
    assert not (Path(config.path) / "models.py").exists(), f"{config.label}: models.py is left"


@pytest.mark.parametrize("config", module_apps(), ids=lambda c: c.label)
def test_one_model_per_file(config: AppConfig) -> None:
    for file in model_files(config):
        name = f"{config.name}.models.{file.stem}"
        module = importlib.import_module(name)
        found = [
            n
            for n, c in vars(module).items()
            if inspect.isclass(c) and c.__module__ == name and issubclass(c, models.Model)
        ]
        # `common.py` holds shared helpers and no model; every other file holds exactly one.
        expected = 0 if file.stem == "common" else 1
        assert len(found) == expected, f"{file}: {len(found)} models ({found}), expected {expected}"


@pytest.mark.parametrize("config", module_apps(), ids=lambda c: c.label)
def test_init_has_only_imports(config: AppConfig) -> None:
    path = Path(config.path) / "models" / "__init__.py"
    for i, node in enumerate(ast.parse(path.read_text(encoding="utf-8")).body):
        docstring = i == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        assert (
            docstring
            or isinstance(node, ast.Import | ast.ImportFrom)
            or (
                isinstance(node, ast.Assign) and [t.id for t in node.targets] == ["__all__"]  # type: ignore[attr-defined]
            )
        ), f"{path}:{node.lineno}: only imports and __all__ belong here"


@pytest.mark.parametrize("config", module_apps(), ids=lambda c: c.label)
def test_every_model_is_importable_from_models(config: AppConfig) -> None:
    package = importlib.import_module(f"{config.name}.models")
    for model in config.get_models():
        assert getattr(package, model.__name__, None) is model, (
            f"{config.name}.models.{model.__name__}"
        )


@pytest.mark.parametrize(
    "module", load_modules(PLATFORM, [], settings.SHISO_SERIES), ids=lambda m: m.name
)
def test_every_module_has_a_tests_package(module: Module) -> None:
    assert (module.path / "tests" / "__init__.py").is_file(), f"{module.name}: no tests/ package"
