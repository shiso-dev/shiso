"""Who sees a menu item (MOD2 part 2a, decision 0162 point 4), as in Odoo.

An item whose action has a model shows when the access rows give the person read on that model;
an item whose action has no model shows when its `groups` matches; `groups` on an item with a model
is refused, because the model's access rows already decide it.
"""

from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.accounts.authority import AuthorityContext
from base.tests.access_snapshot import people
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.test_xml_views import addon, build
from base.view_engine import access, xml_views

pytestmark = pytest.mark.django_db

CLIENT_ACTION = """<odoo>
  <record id="action_x" model="ir.actions.client">
    <field name="name">X</field>
    <field name="tag">x_tag</field>
    <field name="path">/x</field>
  </record>
  <menuitem id="menu_x" name="X" sequence="300"/>
  <menuitem id="menu_x_open" name="Open" parent="menu_x" action="action_x"{groups}/>
</odoo>
"""


def asking(user: Any) -> Request:
    request = Request(APIRequestFactory().get("/"))
    request.user = user
    return request


def shown_to(world: Any, text: str, tmp_path: Any) -> dict[str, bool]:
    module = addon(tmp_path, "extra", {"views/x.xml": text})
    item = next(i for g in build(module).groups if g.key == "extra.menu_x" for i in g.items)
    return {name: item.allowed(asking(user)) for name, user in people(world).items()}


def test_a_model_item_shows_exactly_when_the_rows_give_read(world):  # noqa: F811
    checked = []
    team = people(world)
    for group in xml_views.load().groups:
        for item in group.items:
            if not item.model:
                continue
            checked.append(item.key)
            for name, user in team.items():
                ctx = AuthorityContext.for_user(user)
                allowed = access.load().refusal(item.model, "read", ctx) is None
                assert item.allowed(asking(user)) is allowed, (item.key, name)
    assert {"base.accounts_user_menu", "base.accounts_role_menu"} <= set(checked)


@pytest.mark.parametrize(
    ("groups", "shown"),
    [
        ("", ["administrator", "developer", "functional_consultant", "nobody", "service_account"]),
        (' groups="administrator"', ["administrator"]),
        (' groups="view_inventory:all"', ["administrator"]),
        (
            ' groups="view_inventory:assigned"',
            ["administrator", "developer", "functional_consultant", "service_account"],
        ),
    ],
)
def test_a_model_less_item_shows_exactly_when_its_groups_match(world, tmp_path, groups, shown):  # noqa: F811
    result = shown_to(world, CLIENT_ACTION.format(groups=groups), tmp_path)
    assert {name for name, yes in result.items() if yes} == set(shown), groups


def test_groups_on_an_item_with_a_model_is_refused_naming_path_and_line(tmp_path):
    text = """<odoo>
  <menuitem id="menu_x" name="X" sequence="300"/>
  <menuitem id="m_o" name="O" parent="menu_x"
             action="base.tenancy_project_action" groups="administrator"/>
</odoo>
"""
    with pytest.raises(ImproperlyConfigured) as caught:
        build(addon(tmp_path, "bad", {"views/bad.xml": text}))
    # lxml gives a tag the line where its start tag closes, here the second line of the menuitem
    assert "bad/views/bad.xml:4" in str(caught.value).replace("\\", "/")


def test_a_wrong_groups_value_is_refused_naming_path_and_line(tmp_path):
    with pytest.raises(ImproperlyConfigured) as caught:
        build(
            addon(tmp_path, "bad", {"views/bad.xml": CLIENT_ACTION.format(groups=' groups="nope"')})
        )
    assert "bad/views/bad.xml:8" in str(caught.value).replace("\\", "/")


def test_the_menu_does_not_look_up_a_navigation_module_of_an_app():
    from pathlib import Path

    from base.view_engine import menu

    source = Path(menu.__file__).read_text()
    assert "import_module" not in source and ".navigation" not in source
