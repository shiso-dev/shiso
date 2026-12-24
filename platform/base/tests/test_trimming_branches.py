"""The branches of `trimmed` that decide who sees what (quality packet 2: it was split by steps).

Existing tests cover permissions, fields, smart buttons and actions; these cover the rest: a
condition on a field the person may not see, a related list they may not open, a bulk action
their role does not allow, and a form title that must always be visible.
"""

from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from base.tests.authority_helpers import world as world
from base.tests.permission_surface_helpers import principal
from base.tests.view_engine_helpers import request_for
from base.view_engine.checks import nodes
from base.view_engine.declarations import Field
from base.view_engine.registry import declarations
from base.view_engine.trimming import trimmed

pytestmark = [pytest.mark.smoke, pytest.mark.django_db]


def keys(node: Any) -> list[str]:
    if node is None:
        return []
    return [node["key"], *(k for child in node.get("children", []) for k in keys(child))]


def with_form(model: Any, node: Any) -> Any:
    return replace(model, form=replace(model.form, children=(*model.form.children, node)))


def test_a_condition_on_a_field_the_person_cannot_see_removes_the_node(world):
    request = request_for(principal(world, "developer"))
    env = declarations()["tenancy.Environment"]
    visible = Field(key="shown", field="name", visible=[["name", "=", "x"]])
    hidden = Field(key="hidden", field="name", visible=[["nope", "=", "x"]])
    form = trimmed(with_form(with_form(env, visible), hidden), request)["form"]
    assert "shown" in keys(form) and "hidden" not in keys(form)


def test_a_related_list_the_person_cannot_open_removes_its_field(world):
    request = request_for(principal(world, "developer"))
    models = declarations()
    model = next(
        m for m in models.values() if any(getattr(n, "target_filter", "") for n in nodes(m.form))
    )
    related = next(n for n in nodes(model.form) if getattr(n, "target_filter", ""))
    assert related.key in keys(trimmed(model, request)["form"])
    with patch("base.view_engine.trimming.may_read", return_value=False):
        assert related.key not in keys(trimmed(model, request)["form"])


def test_a_related_list_without_a_readable_card_removes_its_field(world):
    request = request_for(principal(world, "developer"))
    env = declarations()["tenancy.Environment"]
    related = next(n for n in nodes(env.form) if getattr(n, "target_filter", ""))
    with patch("base.view_engine.trimming._Trimmer.card", return_value=None):
        assert related.key not in keys(trimmed(env, request)["form"])


def test_a_bulk_action_is_offered_only_when_its_permission_allows_it(world):
    request = request_for(principal(world, "developer"))
    model = next(m for m in declarations().values() if m.list.bulk and m.list.bulk.groups)
    bulk = model.list.bulk
    assert bulk is not None
    with patch("base.view_engine.trimming.access.who_passes", return_value=True):
        assert trimmed(model, request)["list"]["bulk"]["key"] == bulk.key
    with patch("base.view_engine.trimming.access.who_passes", return_value=False):
        assert "bulk" not in trimmed(model, request)["list"]


def test_a_form_title_outside_what_the_person_can_see_is_a_declaration_error(world):
    request = request_for(principal(world, "developer"))
    env = declarations()["tenancy.Environment"]
    broken = replace(env, form=replace(env.form, title="nope"))
    with pytest.raises(ValueError, match="A form title must always be visible."):
        trimmed(broken, request)


def test_a_button_that_opens_a_create_form_needs_the_right_to_create(world):
    request = request_for(principal(world, "developer"))

    def opens(m: Any) -> list[Any]:
        return [n for n in nodes(m.form) if getattr(n, "action", "") in {a.key for a in m.actions}]

    model = next(m for m in declarations().values() if opens(m))
    button: Any = opens(model)[0]
    opening = replace(
        model,
        actions=tuple(
            replace(a, view="create") if a.key == button.action else a for a in model.actions
        ),
    )
    with patch("base.view_engine.trimming.may_read", return_value=True):
        with patch("base.view_engine.trimming.may_use_list", return_value=True):
            assert button.key in keys(trimmed(opening, request)["form"])
        with patch("base.view_engine.trimming.may_use_list", return_value=False):
            assert button.key not in keys(trimmed(opening, request)["form"])
