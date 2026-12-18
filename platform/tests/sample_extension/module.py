"""The sample add-on as a module of the loader: tests add it to `SHISO_MODULES` with its app."""

import ast
from pathlib import Path

from shiso.modules import Module

HERE = Path(__file__).resolve().parent
APP = "tests.sample_extension.apps.SampleExtensionConfig"


def sample_module() -> Module:
    manifest = ast.literal_eval((HERE / "__manifest__.py").read_text(encoding="utf-8"))
    return Module("sample_extension", HERE, manifest, ("tests.sample_extension",))
