"""Explicit test-only startup configuration; never installed by production settings."""

from tests.sample_extension.module import APP, sample_module
from tests.settings import *  # noqa: F403
from tests.settings import INSTALLED_APPS, SHISO_MODULES

INSTALLED_APPS = [*INSTALLED_APPS, APP]
SHISO_MODULES = [*SHISO_MODULES, sample_module()]
ROOT_URLCONF = "tests.sample_extension.urls"
