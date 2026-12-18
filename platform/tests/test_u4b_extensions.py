"""An add-on changes screens with XML views (`inherit_id`, `xpath`); decision 0162."""

import pytest
from django.test import override_settings

from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.permission_surface_helpers import principal
from base.view_engine.checks import check_views
from base.view_engine.declarations import walk
from base.view_engine.registry import clear_registry, declarations
from tests.sample_extension.module import APP, sample_module


@pytest.fixture
def extension_app(settings):
    with override_settings(
        INSTALLED_APPS=[*settings.INSTALLED_APPS, APP],
        SHISO_MODULES=[*settings.SHISO_MODULES, sample_module()],
    ):
        clear_registry()
        yield
        clear_registry()


def environment_keys() -> set[str]:
    return {node.key for node in walk(declarations()["tenancy.Environment"].form)}


def test_production_registry_has_no_sample_extension(settings):
    clear_registry()
    assert "sample_extension.Notebook" not in declarations()
    assert not {"partner", "notebooks", "environment.notebooks"} & environment_keys()


def test_registry_cache_tracks_installed_apps_without_leaking(settings):
    assert "sample_extension.Notebook" not in declarations()
    with override_settings(
        INSTALLED_APPS=[*settings.INSTALLED_APPS, APP],
        SHISO_MODULES=[*settings.SHISO_MODULES, sample_module()],
    ):
        assert "sample_extension.Notebook" in declarations()
    assert "sample_extension.Notebook" not in declarations()


def test_an_add_on_view_adds_nodes_and_keeps_every_core_node(extension_app):
    core = {"header", "name", "kind", "project", "summary_tab"}
    assert check_views() == []
    assert core | {"project_name", "partner", "notebooks", "environment.notebooks"} <= (
        environment_keys()
    )
    assert "sample_extension.Notebook" in declarations()


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_add_on_nodes_share_the_role_trimmer(extension_app, world, role):
    user = make_admin("ext-admin") if role == "administrator" else principal(world, role)
    payload = str(api_as(user).get("/api/v1/views/tenancy.Environment").json())
    for shown in ("Partner project", "Partner details", "Open notebooks", "environment.notebooks"):
        assert (shown in payload) == (role == "administrator"), shown
