"""The add-on template in `docs/modules/template` loads and does what the guide says.

Run with `--ds=tests.template_addon_settings`, which copies the template to a folder named
`my_addon` and loads it through SHISO_ADDONS_PATH. Under the normal settings they are skipped.
"""

import os

import pytest

from base.accounts import permission_files
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(
        os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.template_addon_settings",
        reason="my_addon is loaded only by tests.template_addon_settings",
    ),
]

MODULES = "/api/v1/models/modules.module/"


def test_the_template_is_in_the_modules_list(users):
    rows = api_as(users["admin"]).get(MODULES).json()["results"]
    row = next(r for r in rows if r["name"] == "my_addon")
    assert (row["origin"], row["is_found"]) == ("Add-on", True)


def test_its_permission_is_in_the_catalogue():
    permission = permission_files.catalogue().permissions["see_project_count"]
    assert permission.shown and "all" in permission.levels


def test_an_administrator_gets_its_computed_field(users, world):
    response = api_as(users["admin"]).get(f"/api/v1/models/tenancy.client/{world.a.pk}")
    assert response.status_code == 200
    assert response.json()["project_count"] == 2  # client A has two projects


def test_the_modules_changes_are_the_three_the_guide_promises(users):
    api = api_as(users["admin"])
    row = next(r for r in api.get(MODULES).json()["results"] if r["name"] == "my_addon")
    detail = api.get(f"{MODULES}{row['id']}").json()
    lines = [r["change"] for r in detail["changes"]]
    assert len(lines) == 2  # the field and the view
    assert "project_count" in lines[0] and "Client form" in lines[1]
    # the permission is the third line; it needs the administrator's confirmation, and so does
    # the record that gives it to a role
    assert [r["change"] for r in detail["security_changes"]] == [
        "changes Role permissions (1 record)",
        "See project counts",
    ]
