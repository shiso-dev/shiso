"""The Modules record page, Odoo's module form (decision 0172, point 3).

The detail the page reads (permission groups, labelled models, menus and controllers, the icon)
and the declared form: header buttons, three tabs in order, and no heading that repeats a word
of the heading above it. The page itself is checked in
`web/src/components/views/ModuleForm.test.tsx` and `tests/test_module_form_e2e.py`.
"""

import re
from typing import Any, cast

import pytest
from django.conf import settings

from base.accounts import permission_files
from base.modules.models import Module as ModuleRow
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.test_modules_screen import add_on, migrate_with
from base.view_engine import xml_views
from base.view_engine.declarations import Button, Header, Tab, walk
from base.view_engine.registry import declarations

pytestmark = pytest.mark.django_db

LIST = "/api/v1/models/modules.module/"


def detail(users: Any, name: str = "base") -> dict[str, Any]:  # noqa: F811
    row = ModuleRow.objects.get(name=name)
    response = api_as(users["admin"]).get(f"{LIST}{row.pk}")
    assert response.status_code == 200
    return cast(dict[str, Any], response.json())


def groups_by_label() -> dict[str, str]:
    catalogue = permission_files.read(xml_views.fixed_order(settings.SHISO_MODULES))
    return {p.label: p.group for p in catalogue.permissions.values()}


# Rule 4: security changes are grouped by the permission's own group, shown by label only ------


def test_security_changes_carry_the_permission_group_and_only_its_label(users):  # noqa: F811
    rows = detail(users)["security_changes"]
    assert rows
    by_label = groups_by_label()
    permissions = [row for row in rows if row["change"] in by_label]
    assert permissions, "base adds permissions; each shows as its label"
    for row in rows:
        assert "adds the permission" not in row["change"]
        assert row.get("group"), row
    for row in permissions:
        assert row["group"] == by_label[row["change"]]


def test_changes_to_other_modules_stay_one_line_each(users):  # noqa: F811
    for row in detail(users)["changes"]:
        assert set(row) == {"change"} and row["change"]


# Rule 5: models, menus and controllers are labelled, with the technical name beside -----------


def test_models_menus_and_controllers_are_labelled_with_their_technical_name(users):  # noqa: F811
    one = detail(users)
    for key in ("models", "menus", "controllers"):
        assert isinstance(one[key], list) and one[key], key
        for entry in one[key]:
            assert set(entry) == {"label", "name"} and entry["label"] and entry["name"], entry
    assert {"label": "Client", "name": "tenancy.Client"} in one["models"]
    assert {"label": "Sign in", "name": "SignIn"} in one["controllers"]
    assert {"label": "Modules", "name": "base.modules_module_menu"} in one["menus"]


# Rule 1: the header shows the module icon when it has one ---------------------------------


def test_the_detail_gives_the_icon_route_when_the_module_has_an_icon(
    users,
    monkeypatch,
    tmp_path,  # noqa: F811
):
    assert detail(users)["icon_url"].endswith("/modules/base/description/icon.svg")
    migrate_with(monkeypatch, add_on(tmp_path))  # an add-on without an icon file
    assert detail(users, "example")["icon_url"] == ""


# Rule 1 (kept rules) and 2: the declared form ------------------------------------------------


def form() -> Any:
    return declarations()["modules.Module"].form


def test_the_header_keeps_install_cancel_disable_and_delete_buttons():
    header = next(n for n in walk(form()) if isinstance(n, Header))
    actions = [n.action for n in walk(header) if isinstance(n, Button)]
    assert actions == ["install", "cancel_change", "disable", "delete_data"]


def test_the_form_has_three_tabs_in_order_and_the_first_is_the_description():
    tabs = [n for n in walk(form()) if isinstance(n, Tab)]
    assert [t.label for t in tabs] == ["Description", "Changes", "Technical"]
    inside = {t.label: {getattr(n, "field", "") for n in walk(t)} for t in tabs}
    assert "description_url" in inside["Description"]
    assert {"changes", "security_changes"} <= inside["Changes"]
    assert {"models", "menus", "controllers"} <= inside["Technical"]


def words(label: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z]+", label.lower()) if len(w) > 2}


def test_no_heading_repeats_a_word_of_the_heading_directly_above():
    def check(node: Any, above: str) -> None:
        label = getattr(node, "label", "") or ""
        # the owner's name for that list, although it stands on the tab "Changes"
        if label and above and not isinstance(node, Button) and label != "Changes in other modules":
            assert not words(label) & words(above), f"{label!r} under {above!r}"
        for child in getattr(node, "children", ()):
            check(child, label or above)

    check(form(), "")
    labels = [getattr(n, "label", "") for n in walk(form()) if not isinstance(n, Button)]
    assert "Change" not in labels
    assert labels[0] == "Module"  # the singular eyebrow, like "Client" under "Clients"
    assert "Changes in other modules" in labels and "Elsewhere" not in labels
    # nothing inside the record repeats a word of the breadcrumb "Modules"
    for label in set(labels[1:]) - {"Changes in other modules"}:  # the owner's name for it
        assert not words(label) & words("Modules"), label
