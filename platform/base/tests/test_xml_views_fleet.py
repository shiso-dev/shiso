"""What the fleet screens needed from the XML loader (MOD2 part 2b-views, decision 0161, point 25).

(a) a status bar is a field with the `statusbar` widget; (b) `invisible` holds a domain, read by
the same parser as the record rules; (c) `create_label` on a list. (d), the generated "No <label>"
for an empty group, is tested with `agents.Host` in `fleet/tests/test_agents_files.py`.
"""

from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured

from base.tests.test_xml_views import NEWLINE, addon, build, inherit, ops
from base.view_engine.declarations import Statusbar, walk
from base.view_engine.registry import declarations


@pytest.fixture(autouse=True)
def screens_loaded():
    declarations()  # fills the model API registry the XML loader reads


def replace_city(inner: str) -> str:
    return inherit(ops("field", "city", "replace", inner)["xpath"])


def built_city(tmp_path: Path, inner: str) -> Any:
    built = build(addon(tmp_path, "ext", {"views/ext.xml": replace_city(inner)}))
    return next(n for n in walk(built.models["tenancy.Client"].form) if n.key == "city")


def test_create_label_is_read_from_the_list(tmp_path):
    text = inherit(
        '<list name="clients.list" position="attributes">'
        '<attribute name="create_label">Add a client</attribute></list>',
        view="base.tenancy_client_view_list",
    )
    built = build(addon(tmp_path, "ext", {"views/ext.xml": text}))
    assert built.models["tenancy.Client"].create_label == "Add a client"
    assert declarations()["tenancy.Client"].create_label == ""


def test_a_statusbar_is_a_field_with_the_statusbar_widget(tmp_path):
    node = built_city(
        tmp_path, '<field name="city" widget="statusbar" statusbar_visible="One Two"/>'
    )
    assert isinstance(node, Statusbar)
    assert (node.widget, node.stages) == ("status", ("One", "Two"))


def test_invisible_is_a_domain_that_hides_the_node_when_it_matches(tmp_path):
    node = built_city(tmp_path, "<field name=\"city\" invisible=\"[('name', '=', '')]\"/>")
    assert node.visible == ["!", ["name", "=", ""]]
    two = "['&amp;', ('name', '=', ''), ('city', '=', '')]"
    node = built_city(tmp_path, f'<field name="city" invisible="{two}"/>')
    assert node.visible == ["!", "&", ["name", "=", ""], ["city", "=", ""]]


INVALID = {
    "invisible that is not a domain": '<field name="city" invisible="yes"/>',
    "invisible with an unknown operator": "<field name=\"city\" invisible=\"[('a', 'like', 1)]\"/>",
    "invisible with two terms and no operator": (
        "<field name=\"city\" invisible=\"[('name', '=', ''), ('city', '=', '')]\"/>"
    ),
}


@pytest.mark.parametrize("case", INVALID)
def test_a_bad_invisible_is_refused_naming_path_and_line(tmp_path, case):
    text = replace_city(NEWLINE + INVALID[case])
    with pytest.raises(ImproperlyConfigured) as caught:
        build(addon(tmp_path, "bad", {"views/bad.xml": text}))
    line = next(i for i, t in enumerate(text.splitlines(), 1) if 'name="city" invisible' in t)
    assert f"bad/views/bad.xml:{line}" in str(caught.value).replace("\\", "/"), case


# (e) A verb button takes `invisible` like any other node (MOD2 ops follow-up) ------------------

BUTTON = (
    '<xpath expr="//button[@name=\'delete\']" position="replace">'
    '{}<button name="delete" string="Delete client" invisible="{}"/></xpath>'
)


def built_button(tmp_path: Path, domain: str) -> Any:
    text = inherit(BUTTON.format(NEWLINE, domain), view="base.tenancy_client_view_form")
    built = build(addon(tmp_path, "ext", {"views/ext.xml": text}))
    return built, next(n for n in walk(built.models["tenancy.Client"].form) if n.key == "delete")


def test_a_verb_button_with_invisible_is_checked_like_any_node(tmp_path):
    from base.view_engine.checks import validate

    built, button = built_button(tmp_path, "[('name', '=', '')]")
    assert button.visible == ["!", ["name", "=", ""]]
    assert validate(built.models["tenancy.Client"], built.models) == []
    built, _ = built_button(tmp_path, "[('nothing', '=', '')]")
    errors = validate(built.models["tenancy.Client"], built.models)
    assert any("Unknown visibility field: delete" in e for e in errors), errors


def test_a_bad_invisible_on_a_verb_button_is_refused_naming_path_and_line(tmp_path):
    text = inherit(BUTTON.format(NEWLINE, "yes"), view="base.tenancy_client_view_form")
    with pytest.raises(ImproperlyConfigured) as caught:
        build(addon(tmp_path, "bad", {"views/bad.xml": text}))
    line = next(i for i, t in enumerate(text.splitlines(), 1) if 'name="delete" string' in t)
    assert f"bad/views/bad.xml:{line}" in str(caught.value).replace("\\", "/")


# (f) `states` is refused: a node hides one way, `invisible` (decision 0169, point 7) -------------


def test_states_on_a_button_is_refused_naming_path_line_and_invisible(tmp_path):
    text = inherit(BUTTON.format(NEWLINE, "[]").replace('invisible="[]"', 'states="a b"'))
    with pytest.raises(ImproperlyConfigured) as caught:
        build(addon(tmp_path, "bad", {"views/bad.xml": text}))
    line = next(i for i, t in enumerate(text.splitlines(), 1) if 'states="a b"' in t)
    message = str(caught.value).replace("\\", "/")
    assert f"bad/views/bad.xml:{line}" in message
    assert "invisible" in message
