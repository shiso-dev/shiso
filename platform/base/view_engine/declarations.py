"""Small immutable declarations; a node key is the name of its XML element."""

from dataclasses import dataclass
from dataclasses import field as data_field
from typing import Any


@dataclass(frozen=True, kw_only=True)
class Node:
    key: str
    label: str = ""
    # Who sees the node: blank, `administrator` or `permission:level`, as in the access rows.
    groups: str = ""
    visible: list[Any] | None = None
    # `path:line` of the XML node it came from (blank for a node built in Python).
    source: str = ""


@dataclass(frozen=True, kw_only=True)
class Field(Node):
    field: str
    widget: str = "text"
    ordering: str = ""
    route: str = ""
    reference_id: str = ""
    display_field: str = ""
    block: bool = False
    weight: float | None = None
    phone_priority: int = 1
    context: str = ""
    # A related list of the record: the filter of the list at `route` that selects its records.
    target_filter: str = ""
    # One plain sentence under the label's "?" icon, shown as a tooltip (decision 0130).
    help: str = ""
    # The field of the record that holds this field's help (a setting's own text), and the one that
    # describes its input where the kind differs from record to record.
    help_field: str = ""
    input_field: str = ""
    # A number that links to this tab of its record, at `route` and the record `reference_id`.
    tab: str = ""
    # What a read-only field shows on a New form before the record exists ("Not invited").
    start: str = ""
    # A list column that is off until the person turns it on in the column chooser.
    optional: bool = False
    # The word for one line of a lines input ("person"), so its button reads "Add person".
    singular: str = ""
    # The keys a `detail_rows` value leaves out ("digest,id"), because another field shows them;
    # of a related table, the columns of the list it leaves out.
    hide: str = ""
    # A related list drawn as the table of its own list, not as cards.
    table: bool = False
    # A related table shows rows first by the `rank` of this field's value (lowest first).
    rank: str = ""
    # A related list with an Add button, for whoever is offered New on its own list.
    create: bool = False
    # From the model, never from the XML: the labels of its choices, and how each value looks.
    labels: dict[str, str] = data_field(default_factory=dict)
    looks: dict[str, dict[str, str]] = data_field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class Input(Field):
    """An input whose type, constraints and writability come from its serializer."""


@dataclass(frozen=True, kw_only=True)
class SettingInput(Input):
    """A record's own value of a setting, as `<settings/>` draws it. `setting` holds its key, and
    in the views answer what the page in Settings says of it."""

    setting: dict[str, Any] = data_field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class Button(Node):
    action: str
    kind: str = "secondary"
    # A verb that is destructive or has `confirm` asks "<label> <name>?" first, showing `confirm`,
    # and toasts afterwards; a destructive one asks with a red button.
    destructive: bool = False
    # No way back for this record, so the message after it offers no Undo.
    final: bool = False
    confirm: str = ""
    # The fields of the form that the question shows with it ("offered_fingerprint"), as far as the
    # record has them: what a person confirms stands in the window.
    confirm_fields: str = ""
    # The dialog a click opens in place of acting at once: "operation", "module", "history",
    # "allow_operations", "server_setup" or "service".
    dialog: str = ""
    # On a phone the button stands in the gear only, so that the header stays one row.
    phone_menu: str = ""


@dataclass(frozen=True, kw_only=True)
class SmartButton(Node):
    action: str


@dataclass(frozen=True, kw_only=True)
class ViewWidget(Node):
    widget: str


@dataclass(frozen=True, kw_only=True)
class Group(Node):
    children: tuple[Node, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Tab(Group):
    pass


def walk(node: Node) -> list[Node]:
    return [node, *(item for child in getattr(node, "children", ()) for item in walk(child))]


@dataclass(frozen=True, kw_only=True)
class Statusbar(Field):
    stages: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Header(Group):
    pass


@dataclass(frozen=True, kw_only=True)
class Chatter(Node):
    """`<chatter/>`: the record's messages, notes and tracked changes, last in the form."""


@dataclass(frozen=True, kw_only=True)
class GroupBy:
    key: str
    label: str
    field: str
    label_field: str = ""
    labels: dict[str, str] = data_field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class Bulk:
    """Row selection on a list with one action for the selected rows. `key` is the row action
    every selected row must allow and names the browser dialog that carries it out."""

    key: str
    label: str
    # Who sees the node: blank, `administrator` or `permission:level`, as in the access rows.
    groups: str = ""


@dataclass(frozen=True, kw_only=True)
class List(Group):
    search: tuple[str, ...] = ()
    group_by: tuple[GroupBy, ...] = ()
    bulk: Bulk | None = None
    # The plural noun of its empty sentence, where `string` does not make one ("messages").
    items: str = ""
    # The output field that holds the address a row opens, where that is not a page of this list.
    route_field: str = ""


@dataclass(frozen=True, kw_only=True)
class Form(Group):
    title: str
    title_context: str = ""
    # The muted example in an empty title input of a new record ("e.g. Staging 2").
    title_placeholder: str = ""
    # The field of the record that holds the help beside the title.
    help_field: str = ""


@dataclass(frozen=True, kw_only=True)
class Filter(Node):
    domain: list[Any]
    # The filters between two `<separator/>`: those of one group mean "or" (as in Odoo).
    group: int = 0


@dataclass(frozen=True, kw_only=True)
class Filters(Group):
    children: tuple[Filter, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Action:
    key: str
    model: str
    route: str
    # "adopt" opens the guided adoption dialog (decision 0128) for the record, not a page.
    view: str = "list"
    # Values beginning with $ are fields of the originating record, never browser domains.
    parameters: dict[str, str] = data_field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class Card:
    title: str
    secondary: str = ""
    statuses: str = ""
    count: str = ""
    count_label: str = "Items"
    count_label_singular: str = "Item"
    # The icon (a key of icon-names.ts / Icon.tsx) drawn in a small box before the title.
    icon: str = ""
    # An optional timestamp line (for example the last heartbeat), shown as an age.
    time: str = ""
    time_label: str = ""
    status_label: str = "Status"
    # A second value of the record, after the status; with `tag_widget`, drawn as that field widget.
    tag: str = ""
    tag_widget: str = ""
    looks: dict[str, dict[str, str]] = data_field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class Workspace:
    model: str
    parent_filter: str
    group_by: str
    title: str = "name"
    # A child field saying what is wrong with an item (`label`, `rank`, `tone`, or nothing), shown
    # as the dot before it; blank when it has none.
    problem: str = ""
    # A child field ranking problem items first (lowest first); without it the pane ranks by the
    # `rank` of the `problem` field.
    rank: str = ""
    # The whole pane, in order: only these group values are listed. `show_empty_groups` keeps an
    # empty one on screen ("None yet"); `create_in_group` adds a "+" that creates a child in it.
    groups: tuple[str, ...] = ()
    show_empty_groups: bool = False
    create_in_group: bool = False
    # The Lucide icon of each group, by group value, and of each item in the pane: a name, or
    # "group" to show the item's group icon. Names are the contract in web/src/lib/icon-names.ts.
    group_icons: dict[str, str] = data_field(default_factory=dict)
    item_icon: str = ""
    # An endpoint, filtered by the parent, whose first row says whether to open the workspace
    # instead of the plain form (the landing after a server's first scan, decision 0110).
    landing: str = ""
    # A server never scanned shows "Not scanned yet" in `scan_group` instead of "None yet", and
    # "Scan running…" while its scan runs; `scanned` is a parent field. The scan itself is a button
    # of the parent's form.
    scan_group: str = ""
    # A group with more than `more_after` items adds a link, smart-button style, that opens the
    # list `more_action` (one of the parent's actions) names, filtered by the parent.
    more_group: str = ""
    more_action: str = ""
    more_label: str = ""
    more_after: int = 8


@dataclass(frozen=True, kw_only=True)
class ModelViews:
    model: str
    label: str
    endpoint: str
    route: str
    view: Any
    list_serializer: Any
    detail_serializer: Any
    list: List
    form: Form
    filters: Filters
    actions: tuple[Action, ...] = ()
    verbs: tuple[str, ...] = ()
    # The primary button on the list, when it is not simply "New <record>".
    card: Card | None = None
    workspace: Workspace | None = None
    # The views the window action offers, in order; the first is the default (decision 0172).
    view_mode: tuple[str, ...] = ("list", "form")
    # A model whose rows open inside another model's workspace without being its child model
    # (Discovery rows open in their server's workspace); the value is that model.
    opens_in: str = ""
