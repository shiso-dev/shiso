"""No queries: invalid declarations fail `check`, including before migrations."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from django.core.checks import Error, Warning, register

from base.inheritance import searchable
from base.view_engine import access
from base.view_engine.declarations import (
    Action,
    Button,
    Field,
    Filter,
    Form,
    Group,
    Input,
    ModelViews,
    Node,
    SettingInput,
    SmartButton,
    ViewWidget,
)
from base.view_engine.domains import leaves, parse, to_q
from base.view_engine.inputs import input_schema
from base.view_engine.registry import declarations
from base.view_engine.widgets import field_widgets, view_widgets

MAX_HELP = 160  # one plain sentence, shown in a tooltip


def nodes(node: Node) -> Iterator[Node]:
    yield node
    if isinstance(node, Group):
        for child in node.children:
            yield from nodes(child)


def _card_errors(declaration: ModelViews, list_fields: set[str]) -> list[str]:
    card = declaration.card
    if card and (
        not {card.title, card.secondary, card.statuses, card.tag, card.count, card.time} - {""}
        <= list_fields
    ):
        return ["Card fields must belong to the list serializer."]
    return []


def _workspace_errors(declaration: ModelViews, models: dict[str, ModelViews]) -> list[str]:
    workspace = declaration.workspace
    if not workspace:
        return []
    target = models.get(workspace.model)
    if target is None:
        return ["Unknown workspace child model."]
    errors: list[str] = []
    child_fields = set(target.list_serializer().fields)
    named = {workspace.group_by, workspace.title, workspace.problem} - {""}
    if not {*named, *([workspace.rank] if workspace.rank else [])} <= child_fields:
        errors.append("Workspace fields must belong to the child serializer.")
    if workspace.create_in_group and not (
        workspace.groups
        and workspace.group_by in target.detail_serializer().fields
        and not target.detail_serializer().fields[workspace.group_by].read_only
    ):
        errors.append("Create in group needs groups and a writable group field.")
    if not set(workspace.group_icons) <= set(workspace.groups):
        errors.append("Group icons must name groups of the pane.")
    if workspace.parent_filter not in getattr(target.view(), "filter_params", {}):
        errors.append("Workspace parent filter must belong to the child allowlist.")
    return errors


def _groups_error(groups: str) -> str | None:
    """Why a node's `groups` is not a "who" of the access rows, or None."""
    if not groups:
        return None
    permission, _, level = groups.partition(":")
    error = access.who_error(permission, level)
    return f"Unknown groups {groups!r}: {error}" if error else None


def _opens_in_errors(
    declaration: ModelViews, models: dict[str, ModelViews], list_fields: set[str]
) -> list[str]:
    if not declaration.opens_in:
        return []
    parent = models.get(declaration.opens_in)
    if parent and parent.workspace and parent.workspace.parent_filter in list_fields:
        return []
    return ["Opens-in needs a model whose workspace filters by a listed field."]


def _list_errors(
    declaration: ModelViews, filters: dict[str, str], list_fields: set[str]
) -> list[str]:
    """The bulk action and the group-by choices of the list."""
    errors: list[str] = []
    bulk = declaration.list.bulk
    if bulk and (error := _groups_error(bulk.groups)):
        errors.append(error)
    if declaration.list.route_field and declaration.list.route_field not in list_fields:
        errors.append(f"Unknown route field: {declaration.list.route_field}")
    group_keys: set[str] = set()
    for group in declaration.list.group_by:
        if group.key not in filters:
            errors.append(f"Group-by field outside the list filter allowlist: {group.key}")
        if group.field not in list_fields or (
            group.label_field and group.label_field not in list_fields
        ):
            errors.append(f"Group-by field outside serializer visibility: {group.key}")
        if group.key in group_keys:
            errors.append(f"Duplicate group-by field: {group.key}")
        group_keys.add(group.key)
    return errors


def _action_errors(
    declaration: ModelViews, action: Action, models: dict[str, ModelViews]
) -> list[str]:
    if action.model not in models:
        return [f"Unknown action model: {action.model}"]
    if action.view not in {"list", "create", "adopt"}:
        return ["Actions open lists, a single create form or the adoption dialog."]
    errors: list[str] = []
    target_declaration = models[action.model]
    target = target_declaration.view()
    if action.route != target_declaration.route:
        errors.append(f"Action route differs from the target model: {action.key}")
    source_fields = set(declaration.detail_serializer().fields)
    if any(
        value.startswith("$") and value[1:] not in source_fields
        for value in action.parameters.values()
    ):
        errors.append(f"Unknown action source field: {action.key}")
    allowed = (
        {
            name
            for name, field in target_declaration.detail_serializer().fields.items()
            if not field.read_only
        }
        if action.view == "create"
        else {*getattr(target, "filter_params", {}), *getattr(target, "filter_text", {})}
    )
    if not set(action.parameters) <= allowed:
        errors.append(f"Unsupported action filters: {action.key}")
    return errors


@dataclass(frozen=True)
class _Tree:
    """What the nodes of one tree (list, form or filters) are checked against."""

    declaration: ModelViews
    models: dict[str, ModelViews]
    view: Any
    filters: dict[str, str]
    actions: dict[str, Action]
    root: Node
    serializer: Any
    declared: set[str]

    @property
    def has_labels(self) -> bool:
        """A form's labels and a list's column heads are where a help icon stands."""
        return self.in_form or self.root is self.declaration.list

    @property
    def in_form(self) -> bool:
        return self.root is self.declaration.form


def _bad_help(text: str, limit: int = MAX_HELP) -> bool:
    """One plain sentence, or one on each line: the help of a column that explains its words."""
    return any(
        line != line.strip() or len(line) > limit or not line.endswith(".")
        for line in text.split("\n")
    )


def _layout_errors(node: Field, tree: _Tree) -> list[str]:
    errors: list[str] = []
    if node.context and node.context not in tree.declared:
        errors.append(f"Unknown field context: {node.context}")
    if (node.weight is not None and node.weight <= 0) or node.phone_priority < 1:
        errors.append(f"Invalid layout meaning hint: {node.key}")
    limit = MAX_HELP
    if isinstance(node, SettingInput):
        # a setting explains itself at more length, and may end with the sentence about servers
        from base.configuration.models.setting import MAX_HELP as SETTING_HELP
        from base.view_engine.xml_views import SERVER_FIRST

        limit = SETTING_HELP + len(SERVER_FIRST) + 1
    if node.help and (not tree.has_labels or _bad_help(node.help, limit)):
        errors.append(f"Help must be one plain sentence on a form field or a column: {node.key}")
    return errors


def _display_fields(node: Field, tree: _Tree) -> set[str]:
    """A related list shows a field of its own rows; any other field one of this record."""
    if not node.target_filter:
        return tree.declared
    related = next((m for m in tree.models.values() if m.route == node.route), None)
    return set(related.list_serializer().fields) if related else set()


def _reference_errors(node: Field, tree: _Tree) -> list[str]:
    errors: list[str] = []
    if node.reference_id and node.reference_id not in tree.declared:
        errors.append(f"Unknown reference field: {node.reference_id}")
    if node.display_field and node.display_field not in _display_fields(node, tree):
        errors.append(f"Unknown display field: {node.display_field}")
    if node.field not in tree.declared:
        errors.append(f"Unknown field: {node.field}")
    if node.help_field and node.help_field not in tree.declared:
        errors.append(f"Unknown help field: {node.help_field}")
    if node.input_field and node.input_field not in tree.declared:
        errors.append(f"Unknown input field: {node.input_field}")
    if node.widget not in field_widgets() | view_widgets():  # as the XML reader allows
        errors.append(f"Unknown field widget: {node.widget}")
    return errors


def _lookup_errors(node: Field, tree: _Tree) -> list[str]:
    errors: list[str] = []
    view, ordering = tree.view, [node.ordering] if node.ordering else []
    if node.route and not (node.reference_id or node.target_filter):
        errors.append(f"A field with a route needs a reference or a target filter: {node.key}")
    if node.target_filter:
        related = next((m for m in tree.models.values() if m.route == node.route), None)
        filters = getattr(related.view, "filter_params", {}) if related else {}
        records = getattr(related.view, "filter_records", {}) if related else {}
        if related is None or node.target_filter not in {*filters, *records}:
            errors.append(f"Unknown related filter: {node.key}")
        elif not related.card:
            errors.append(f"A related list needs a card for its rows: {node.key}")
        if node.rank and related and node.rank not in related.list_serializer().fields:
            errors.append(f"Unknown rank field: {node.key}")
        if related is not None:  # a related list is ordered by the list it shows
            view = related.view
            names = node.ordering.split(",") if node.ordering else []
            ordering = [name.removeprefix("-") for name in names]
    if any(name not in view.ordering_fields for name in ordering):
        errors.append(f"Unsupported ordering: {node.ordering}")
    return errors


def _input_errors(node: Input, tree: _Tree) -> list[str]:
    errors: list[str] = []
    if not tree.in_form:
        errors.append("Inputs belong to a form, not an editable list.")
    field = tree.serializer().fields[node.field]
    if field.read_only:
        errors.append(f"Input field is not writable: {node.field}")
        return errors
    try:
        schema = input_schema(field, tree.models)
        if node.widget == "line_table" and schema["type"] != "lines":
            errors.append(f"Line table requires a list of objects: {node.field}")
        if schema["type"] == "lines" and any(
            col["input"]["type"] in {"lines", "reference"} for col in schema["columns"]
        ):
            errors.append(f"Line table columns must be simple inputs: {node.field}")
    except ValueError as exc:
        errors.append(str(exc))
    return errors


def _line_table_errors(node: Field, tree: _Tree) -> list[str]:
    try:
        ok = input_schema(tree.serializer().fields[node.field], tree.models)["type"] == "lines"
    except ValueError:
        ok = False
    return [] if ok else [f"Line table requires a list of objects: {node.field}"]


def _field_errors(node: Field, tree: _Tree) -> list[str]:
    errors = [*_layout_errors(node, tree), *_reference_errors(node, tree)]
    errors += _lookup_errors(node, tree)
    if isinstance(node, Input) and node.field in tree.declared:
        errors += _input_errors(node, tree)
    elif node.widget == "line_table" and node.field in tree.declared:
        errors += _line_table_errors(node, tree)
    return errors


def _form_errors(node: Form, tree: _Tree) -> list[str]:
    errors: list[str] = []
    if node.title not in tree.declared:
        errors.append(f"Unknown title field: {node.title}")
    if node.title_context and node.title_context not in tree.declared:
        errors.append(f"Unknown title context: {node.title_context}")
    if node.help_field and node.help_field not in tree.declared:
        errors.append(f"Unknown help field: {node.help_field}")
    return errors


def _button_errors(node: Button, tree: _Tree) -> list[str]:
    errors: list[str] = []
    generic_actions = getattr(getattr(tree.view, "api", None), "actions", ())
    method = {"edit": "partial_update", "delete": "destroy"}.get(node.action, node.action)
    if node.action in tree.actions:
        pass
    elif node.action not in tree.declaration.verbs or not (
        hasattr(tree.view, method) or any(a.key == node.action for a in generic_actions)
    ):
        errors.append(f"Unknown verb: {node.action}")
    if unknown := set(filter(None, node.confirm_fields.split(","))) - tree.declared:
        errors.append(f"Unknown confirm fields: {', '.join(sorted(unknown))}")
    if node.action not in tree.actions and node.groups:
        errors.append(f"Button {node.key} must use object actions only.")
    return errors


def _smart_button_errors(node: SmartButton, tree: _Tree) -> list[str]:
    if node.action not in tree.actions:
        return [f"Unknown smart action: {node.action}"]
    if tree.actions[node.action].view != "list":
        return [f"Smart buttons open lists: {node.action}"]
    return []


def _condition_errors(node: Node, tree: _Tree) -> list[str]:
    """The visibility condition and, of a filter, its domain."""
    errors: list[str] = []
    try:
        if node.visible is not None:
            parse(node.visible)
            if any(name not in tree.declared for name, _, _ in leaves(node.visible)):
                errors.append(f"Unknown visibility field: {node.key}")
        if isinstance(node, Filter):
            to_q(node.domain, tree.filters)
    except (ValueError, TypeError) as exc:
        errors.append(f"{node.key}: {exc}")
    return errors


def _node_errors(node: Node, tree: _Tree) -> list[str]:
    errors: list[str] = []
    if error := _groups_error(node.groups):
        errors.append(error)
    if isinstance(node, Field):
        errors += _field_errors(node, tree)
    if isinstance(node, Form):
        errors += _form_errors(node, tree)
    if isinstance(node, Button):
        errors += _button_errors(node, tree)
    if isinstance(node, SmartButton):
        errors += _smart_button_errors(node, tree)
    if isinstance(node, ViewWidget) and node.widget not in view_widgets():
        errors.append(f"Unknown view widget: {node.widget}")
    return errors + _condition_errors(node, tree)


def _tree_errors(tree: _Tree) -> list[str]:
    errors: list[str] = []
    keys: set[str] = set()
    for node in nodes(tree.root):
        if not node.key or node.key in keys:
            errors.append(f"Missing or duplicate key: {node.key}")
        keys.add(node.key)
        errors += [f"{node.source}: {e}" if node.source else e for e in _node_errors(node, tree)]
    search = tree.declaration.list.search
    if tree.root is tree.declaration.list and not set(search) <= set(tree.view.search_fields):
        errors.append("Search fields outside the list allowlist.")
    return errors


def validate(declaration: ModelViews, models: dict[str, ModelViews]) -> list[str]:
    view = declaration.view()
    filters = {**getattr(view, "filter_params", {}), **getattr(view, "filter_text", {})}
    meta = getattr(declaration.list_serializer, "Meta", None)
    filters |= {name: name for name in searchable(getattr(meta, "model", None))}
    actions = {action.key: action for action in declaration.actions}
    list_fields = set(declaration.list_serializer().fields)
    errors = _card_errors(declaration, list_fields)
    errors += _workspace_errors(declaration, models)
    errors += _opens_in_errors(declaration, models, list_fields)
    errors += _list_errors(declaration, filters, list_fields)
    if len(actions) != len(declaration.actions):
        errors.append("Duplicate action key.")
    for action in actions.values():
        errors += _action_errors(declaration, action, models)
    for root, serializer in (
        (declaration.list, declaration.list_serializer),
        (declaration.form, declaration.detail_serializer),
        (declaration.filters, declaration.list_serializer),
    ):
        declared = set(serializer().fields)
        tree = _Tree(declaration, models, view, filters, actions, root, serializer, declared)
        errors += _tree_errors(tree)
    return errors


@register()
def check_views(app_configs: Any = None, **kwargs: Any) -> list[Error | Warning]:
    try:
        models = declarations()
    except ValueError as exc:
        return [Error(str(exc), id="view_engine.E001")]
    return [
        Error(message, obj=model, id="view_engine.E001")
        for model, declaration in models.items()
        for message in validate(declaration, models)
    ]
