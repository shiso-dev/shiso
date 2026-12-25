"""Every error `validate` can give has a test (quality packet 2: the check was split by steps).

Each case breaks one declaration on purpose and expects the one message that names it.
"""

from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from base.view_engine.checks import validate
from base.view_engine.declarations import (
    Bulk,
    Field,
    GroupBy,
    Input,
    SmartButton,
)
from base.view_engine.registry import declarations

pytestmark = pytest.mark.smoke


def first(models: dict[str, Any], test: Any) -> Any:
    return next(m for m in models.values() if test(m))


def with_form(model: Any, node: Any) -> Any:
    return replace(model, form=replace(model.form, children=(*model.form.children, node)))


def with_list(model: Any, node: Any) -> Any:
    return replace(model, list=replace(model.list, children=(*model.list.children, node)))


def parent_of_workspace(models: dict[str, Any]) -> Any:
    return first(models, lambda m: m.workspace)


def a_model_with_actions(models: dict[str, Any]) -> Any:
    """A grouped list with actions of its own. No model of `base` declares both, so the client's
    actions are lent to the project's list."""
    return replace(models["tenancy.Project"], actions=models["tenancy.Client"].actions)


CASES: dict[str, tuple[Any, str]] = {
    "unknown workspace child": (
        lambda m: replace(
            parent_of_workspace(m),
            workspace=replace(parent_of_workspace(m).workspace, model="nope.Nope"),
        ),
        "Unknown workspace child model.",
    ),
    "workspace field outside the child serializer": (
        lambda m: replace(
            parent_of_workspace(m),
            workspace=replace(parent_of_workspace(m).workspace, title="nope"),
        ),
        "Workspace fields must belong to the child serializer.",
    ),
    "group icon outside the groups": (
        lambda m: replace(
            parent_of_workspace(m),
            workspace=replace(
                parent_of_workspace(m).workspace, groups=("a",), group_icons={"zzz": "globe"}
            ),
        ),
        "Group icons must name groups of the pane.",
    ),
    "opens-in without a workspace parent": (
        lambda m: replace(a_model_with_actions(m), opens_in="nope.Nope"),
        "Opens-in needs a model whose workspace filters by a listed field.",
    ),
    "bulk with unknown groups": (
        lambda m: replace(
            a_model_with_actions(m),
            list=replace(
                a_model_with_actions(m).list, bulk=Bulk(key="x", label="X", groups="nope")
            ),
        ),
        "Unknown groups 'nope': unknown permission 'nope'",
    ),
    "duplicate group-by": (
        lambda m: replace(
            a_model_with_actions(m),
            list=replace(
                a_model_with_actions(m).list,
                group_by=(a_model_with_actions(m).list.group_by[0],) * 2,
            ),
        ),
        "Duplicate group-by field",
    ),
    "group-by outside the filter allowlist": (
        lambda m: replace(
            a_model_with_actions(m),
            list=replace(
                a_model_with_actions(m).list, group_by=(GroupBy(key="zzz", label="Z", field="zzz"),)
            ),
        ),
        "Group-by field outside the list filter allowlist: zzz",
    ),
    "action opens something else": (
        lambda m: replace(
            a_model_with_actions(m),
            actions=(replace(a_model_with_actions(m).actions[0], view="bogus"),),
        ),
        "Actions open lists, a single create form or the adoption dialog.",
    ),
    "action to the wrong route": (
        lambda m: replace(
            a_model_with_actions(m),
            actions=(replace(a_model_with_actions(m).actions[0], route="/nowhere"),),
        ),
        "Action route differs from the target model",
    ),
    "action takes a field the source lacks": (
        lambda m: replace(
            a_model_with_actions(m),
            actions=(replace(a_model_with_actions(m).actions[0], parameters={"x": "$nope"}),),
        ),
        "Unknown action source field",
    ),
    "duplicate action key": (
        lambda m: replace(
            a_model_with_actions(m), actions=(a_model_with_actions(m).actions[0],) * 2
        ),
        "Duplicate action key.",
    ),
    "unknown field context": (
        lambda m: with_form(m["tenancy.Environment"], Field(key="b", field="name", context="nope")),
        "Unknown field context: nope",
    ),
    "weight below zero": (
        lambda m: with_form(m["tenancy.Environment"], Field(key="b", field="name", weight=0)),
        "Invalid layout meaning hint: b",
    ),
    "unknown reference field": (
        lambda m: with_form(
            m["tenancy.Environment"], Field(key="b", field="name", reference_id="nope")
        ),
        "Unknown reference field: nope",
    ),
    "unknown display field": (
        lambda m: with_form(
            m["tenancy.Environment"], Field(key="b", field="name", display_field="nope")
        ),
        "Unknown display field: nope",
    ),
    "related filter the list does not allow": (
        lambda m: with_form(
            m["tenancy.Environment"],
            Field(key="b", field="name", route="/nowhere", target_filter="nope"),
        ),
        "Unknown related filter: b",
    ),
    "related list ordering its list does not allow": (
        lambda m: with_form(
            m["tenancy.Environment"],
            Field(
                key="b",
                field="name",
                route="/operations",
                target_filter="environment",
                ordering="-nope",
            ),
        ),
        "Unsupported ordering: -nope",
    ),
    "related list with an empty name in its ordering": (
        lambda m: with_form(
            m["tenancy.Environment"],
            Field(
                key="b",
                field="name",
                route="/operations",
                target_filter="environment",
                ordering="state,",
            ),
        ),
        "Unsupported ordering: state,",
    ),
    "related list naming a field its rows do not have": (
        lambda m: with_form(
            m["tenancy.Environment"],
            Field(
                key="b",
                field="name",
                route="/operations",
                target_filter="environment",
                display_field="nope",
            ),
        ),
        "Unknown display field: nope",
    ),
    "related list without a target filter": (
        lambda m: with_form(
            m["tenancy.Environment"],
            Field(key="b", field="name", route="/operations", widget="related_records"),
        ),
        "A field with a route needs a reference or a target filter: b",
    ),
    "input in a list": (
        lambda m: with_list(m["tenancy.Environment"], Input(key="b", field="name")),
        "Inputs belong to a form, not an editable list.",
    ),
    "line table over a plain field": (
        lambda m: with_form(
            m["tenancy.Environment"], Input(key="b", field="name", widget="line_table")
        ),
        "Line table requires a list of objects: name",
    ),
    "read-only line table over a plain field": (
        lambda m: with_form(
            m["tenancy.Environment"], Field(key="b", field="name", widget="line_table")
        ),
        "Line table requires a list of objects: name",
    ),
    "form title outside the serializer": (
        lambda m: replace(
            m["tenancy.Environment"], form=replace(m["tenancy.Environment"].form, title="nope")
        ),
        "Unknown title field: nope",
    ),
    "form title context outside the serializer": (
        lambda m: replace(
            m["tenancy.Environment"],
            form=replace(m["tenancy.Environment"].form, title_context="nope"),
        ),
        "Unknown title context: nope",
    ),
    "smart button over a create action": (
        lambda m: smart_over_create(m),
        "Smart buttons open lists:",
    ),
}


def smart_over_create(models: dict[str, Any]) -> Any:
    model = a_model_with_actions(models)
    action = replace(model.actions[0], view="create")
    return with_form(replace(model, actions=(action,)), SmartButton(key="s", action=action.key))


@pytest.mark.parametrize("case", CASES)
def test_the_check_names_each_broken_declaration(case):
    models = declarations()
    build, message = CASES[case]
    broken = build(models)
    assert any(message in error for error in validate(broken, {**models, broken.model: broken})), (
        case
    )


def test_a_line_table_of_nested_lines_or_references_is_refused():
    models = declarations()
    schema = {"type": "lines", "columns": [{"input": {"type": "reference"}}]}
    broken = with_form(
        models["tenancy.Environment"], Input(key="b", field="name", widget="line_table")
    )
    with patch("base.view_engine.checks.input_schema", return_value=schema):
        errors = validate(broken, models)
    assert any("Line table columns must be simple inputs: name" in e for e in errors)


def test_a_field_input_that_cannot_describe_itself_gives_its_own_message():
    models = declarations()
    broken = with_form(models["tenancy.Environment"], Input(key="b", field="name"))
    with patch("base.view_engine.checks.input_schema", side_effect=ValueError("no schema")):
        assert "no schema" in validate(broken, models)


def test_a_related_list_of_a_model_without_a_card_is_refused():
    models = declarations()
    bare = replace(models["tenancy.Project"], card=None)
    broken = with_form(
        models["tenancy.Client"],
        Field(key="b", field="name", route="/projects", target_filter="client"),
    )
    errors = validate(broken, {**models, bare.model: bare})
    assert any("A related list needs a card for its rows: b" in e for e in errors)


def test_the_shipped_declarations_have_no_errors():
    models = declarations()
    assert [e for m in models.values() for e in validate(m, models)] == []
