"""Trim before serialising; invisible nodes and unused actions never cross the wire."""

import hashlib
import json
from dataclasses import asdict, fields
from functools import cached_property
from typing import Any

from django.apps import apps
from rest_framework.request import Request

from base.accounts import action_reasons as reasons
from base.accounts.api import IsAdministrator
from base.accounts.list_permissions import may_read, may_use_list
from base.accounts.scoping import authority_of
from base.configurable import ENVIRONMENT, PROJECT
from base.inheritance import searchable
from base.view_engine import access
from base.view_engine.conditions import LABELS, column_of, field_label, filter_options
from base.view_engine.declarations import (
    Action,
    Button,
    Field,
    Filter,
    Filters,
    Form,
    Group,
    Input,
    List,
    ModelViews,
    Node,
    SettingInput,
    SmartButton,
)
from base.view_engine.domains import leaves
from base.view_engine.group_keys import PERIODS
from base.view_engine.inputs import input_schema
from base.view_engine.menu import offers_new
from base.view_engine.registry import declarations


class _Trimmer:
    """One request's view of one model's declaration: what it may see, and which actions it uses."""

    def __init__(self, declaration: ModelViews, request: Request):
        self.declaration = declaration
        self.request = request
        self.models = declarations()
        self.actions = {action.key: action for action in declaration.actions}
        self.used: set[str] = set()
        self.permissions: dict[str, bool] = {}
        serializers = [declaration.list_serializer, declaration.detail_serializer]
        self.visible = [cls(context={"request": request}).visible_fields() for cls in serializers]
        self.writable = declaration.detail_serializer(context={"request": request}).fields
        # Domains in filters use public query parameter names, not serializer field names.
        self.list_view = declaration.view()
        lookups = {
            **getattr(self.list_view, "filter_params", {}),
            **getattr(self.list_view, "filter_text", {}),
        }
        self.filter_fields = {
            name
            for name, lookup in lookups.items()
            if lookup.removesuffix("_id") in self.visible[0] or name in self.visible[0]
        } | (set(searchable(declaration.list_serializer.Meta.model)) & self.visible[0])

    def allowed(self, groups: str) -> bool:
        """Whether the person is among `groups`, asked as an access row asks it."""
        if groups not in self.permissions:
            permission, _, level = groups.partition(":")
            self.permissions[groups] = access.who_passes(
                permission, level, authority_of(self.request)
            )
        return self.permissions[groups]

    def hidden(self, node: Node, allowed: set[str]) -> bool:
        """The node names something this request may not see: a group, a field or a list."""
        if node.groups and not self.allowed(node.groups):
            return True
        if isinstance(node, Field) and node.field.split(".")[0] not in allowed:
            return True
        if isinstance(node, Field) and node.target_filter:
            related = next(m for m in self.models.values() if m.route == node.route)
            # nor a list whose rows it could not draw: their card's title is not theirs to see
            if (
                not may_read(self.request, related.view)
                or not _Trimmer(related, self.request).card()
            ):
                return True
        if isinstance(node, Filter) and any(
            name not in allowed for name, _, _ in leaves(node.domain)
        ):
            return True
        if node.visible and any(
            name.split(".")[0] not in allowed for name, _, _ in leaves(node.visible)
        ):
            return True
        return False

    def action_hidden(self, action: Action) -> bool:
        """The action the button opens is a list or form this request may not open."""
        target = self.models[action.model]
        if not may_read(self.request, target.view):
            return True
        if action.view == "create" and not may_use_list(self.request, target.view, "POST"):
            return True
        self.used.add(action.key)
        return False

    def trim(self, node: Node, allowed: set[str]) -> dict[str, Any] | None:
        if self.hidden(node, allowed):
            return None
        opened = self.actions.get(node.action) if isinstance(node, (SmartButton, Button)) else None
        if opened is not None and self.action_hidden(opened):
            return None
        if isinstance(node, Filters) and not node.children:
            return {"type": "filters", "key": node.key, "children": []}
        # `source` is the XML file and line on the server: never sent.
        data = {
            f.name: getattr(node, f.name)
            for f in fields(node)
            if f.name not in {"groups", "children", "group_by", "bulk", "source", "create"}
            and getattr(node, f.name) is not None
            and not (
                f.name
                in (
                    "labels",
                    "looks",
                    "items",
                    "hide",
                    "table",
                    "rank",
                    "tab",
                    "route_field",
                    "confirm_fields",
                    "phone_menu",
                    "group",
                )
                and not getattr(node, f.name)
            )
        }
        if isinstance(node, Group):
            children = [
                item for child in node.children if (item := self.trim(child, allowed)) is not None
            ]
            if not children and not isinstance(node, Filters):
                return None
            data["children"] = children
        if isinstance(node, Form) and node.title not in allowed:
            raise ValueError("A form title must always be visible.")
        data["type"] = type(node).__name__.lower()
        self.blank_contexts(node, allowed, data)
        self.add_related_list(node, data)
        if isinstance(node, List):
            self.add_list_options(node, allowed, data)
        if opened is not None and isinstance(node, Button):
            data["open_action"] = True
        if isinstance(node, Input):
            self.add_input(node, data)
            data["type"] = "field"
        self.add_read_only_table(node, data)
        return data

    @staticmethod
    def blank_contexts(node: Node, allowed: set[str], data: dict[str, Any]) -> None:
        if isinstance(node, Field) and node.context not in allowed:
            data["context"] = ""
        if isinstance(node, Form) and node.title_context not in allowed:
            data["title_context"] = ""

    def address_filters(self) -> list[dict[str, Any]]:
        """The records a link can narrow this list to (`/commits?branch=7`), so that its search
        field names the one the address holds."""
        targets = {name.split(".")[1].lower(): target for name, target in self.models.items()}
        return [
            {
                "key": key,
                "label": LABELS.get(key, targets[key].form.label),
                "endpoint": targets[key].endpoint,
                "title": targets[key].form.title,
            }
            for key in getattr(self.list_view, "filter_params", {})
            if key in targets and may_read(self.request, targets[key].view)
        ]

    def add_list_options(self, node: List, allowed: set[str], data: dict[str, Any]) -> None:
        data["filter_options"] = filter_options(self.declaration, self.request)
        data["address_filters"] = self.address_filters()
        dates = {option["key"] for option in data["filter_options"] if option["type"] == "datetime"}
        columns = self.declaration.list_serializer().fields
        titles = {item.field: item.label for item in node.children if isinstance(item, Field)}
        model = self.declaration.list_serializer.Meta.model
        data["search_options"] = [
            {
                "key": key,
                "label": LABELS.get(key)
                or field_label(self.declaration, model, key, key, titles.get(column) or ""),
            }
            for key in node.search
            if (column := column_of(key, columns, allowed)) and key in self.list_view.search_fields
        ]
        data["search"] = [item["key"] for item in data["search_options"]]
        data["shared_filters"] = IsAdministrator().allows(self.request, self.list_view)
        data["group_by"] = [
            {
                "key": group.key,
                "label": group.label,
                **({"periods": list(PERIODS)} if group.key in dates else {}),
            }
            for group in node.group_by
            if group.field in allowed
            and (not group.label_field or group.label_field in allowed)
            and group.key in self.filter_fields
        ]
        bulk = node.bulk
        if bulk and (not bulk.groups or self.allowed(bulk.groups)):
            data["bulk"] = {"key": bulk.key, "label": bulk.label}

    def add_related_list(self, node: Node, data: dict[str, Any]) -> None:
        """Where a related list is read, and its card: how one row looks."""
        if not (isinstance(node, Field) and node.target_filter):
            return
        related = next(m for m in self.models.values() if m.route == node.route)
        trimmer = _Trimmer(related, self.request)
        data["related"] = {
            "endpoint": related.endpoint,
            "label": related.label,
            "card": trimmer.card(),
        }
        if node.table:
            data["related"]["list"] = trimmer.table(node.hide.split(","))
        if node.create and offers_new(related, self.request):
            data["related"]["create"] = True

    def table(self, hidden: list[str]) -> dict[str, Any]:
        """The list as a related table draws it: the columns it shows by default, without the
        hidden ones and without sorting or the line under the name, which repeats the record."""
        node = self.declaration.list
        columns = []
        for child in node.children:
            if isinstance(child, Field) and (child.optional or child.field in hidden):
                continue
            if (data := self.trim(child, self.visible[0])) is not None:
                columns.append({**data, "context": "", "ordering": ""})
        table = {"type": "list", "key": node.key, "label": node.label, "children": columns}
        return {**table, "route_field": node.route_field} if node.route_field else table

    def add_read_only_table(self, node: Node, data: dict[str, Any]) -> None:
        """A read-only list of objects uses the same table; the serializer gives its columns."""
        if type(node) is Field and node.widget == "line_table":
            data["columns"] = input_schema(self.writable[node.field], self.models)["columns"]

    def add_input(self, node: Input, data: dict[str, Any]) -> None:
        field = self.writable[node.field]
        if node.widget == "line_table":
            data["columns"] = input_schema(field, self.models)["columns"]
        if field.read_only:
            return
        data["input"] = input_schema(field, self.models)
        if data["input"]["type"] == "reference":
            target = next(
                item for item in self.models.values() if item.endpoint == data["input"]["endpoint"]
            )
            if not may_read(self.request, target.view):
                data.pop("input")
        if isinstance(node, SettingInput):
            self.add_setting(node, data)

    @cached_property
    def settings(self) -> dict[str, Any]:
        """Read once for a page, however many settings it shows."""
        from base.configuration.models import Setting  # this module loads before the apps do

        return {setting.key: setting for setting in Setting.objects.all()}

    def add_setting(self, node: SettingInput, data: dict[str, Any]) -> None:
        """What the page in Settings says of it, with its limits of the moment."""
        from base.configuration.section_api import described  # this module loads before the apps do

        setting = self.settings[node.setting["key"]]
        said = described(setting, "")
        data["input"] = {**data["input"], **said["value_input"]}
        level = apps.get_model(self.declaration.model).settings_level
        data["setting"] = {
            **{k: said[k] for k in ("default", "default_text", "minimum", "maximum", "warning")},
            "zero_word": setting.zero_word,
            # a value of this level may also come from a record above it, which the page says
            "above": level in (PROJECT, ENVIRONMENT),
            "note": node.setting["note"],
        }

    def more_action(self) -> str:
        """The workspace's link to a full list, when this request may open that list."""
        workspace = self.declaration.workspace
        more = workspace.more_action if workspace else ""
        if (
            more
            and more in self.actions
            and may_read(self.request, self.models[self.actions[more].model].view)
        ):
            self.used.add(more)  # the workspace links to this list
            return more
        return ""

    def used_actions(self) -> list[dict[str, Any]]:
        return [
            {
                **{f.name: getattr(action, f.name) for f in fields(action)},
                "endpoint": self.models[action.model].endpoint,
            }
            for key, action in self.actions.items()
            if key in self.used
        ]

    def card(self) -> dict[str, Any] | None:
        if not self.declaration.card:
            return None
        card = asdict(self.declaration.card)
        for hint in ("title", "secondary", "statuses", "tag", "count", "time"):
            if card[hint] not in self.visible[0]:
                card[hint] = ""
        return card if card["title"] else None

    def workspace(self, more: str) -> dict[str, Any] | None:
        workspace = self.declaration.workspace
        if not workspace:
            return None
        target = self.models[workspace.model]
        child_fields = target.list_serializer(context={"request": self.request}).visible_fields()
        named = {workspace.title, workspace.group_by, workspace.problem, workspace.rank} - {""}
        if not (may_read(self.request, target.view) and named <= child_fields):
            return None
        return {
            **asdict(workspace),
            "more_action": more,
            "resource": {
                "model": target.model,
                "endpoint": target.endpoint,
                "route": target.route,
                "label": target.label,
            },
        }

    def workspace_parent(self) -> dict[str, Any] | None:
        """A model that is another model's workspace child opens inside it (project-first
        trails). Of several parents, the last one wins."""
        found = None
        for parent in self.models.values():
            if (
                parent.workspace
                and (
                    parent.workspace.model == self.declaration.model
                    or parent.model == self.declaration.opens_in
                )
                and may_read(self.request, parent.view)
            ):
                found = {
                    "model": parent.model,
                    "route": parent.route,
                    "label": parent.label,
                    "endpoint": parent.endpoint,
                    "title": parent.form.title,
                    "parent_filter": parent.workspace.parent_filter,
                }
        return found


def view_mode_for(declaration: ModelViews, trimmer: _Trimmer) -> list[str]:
    """The views this person is offered: no card when they cannot see the card's title field."""
    card = trimmer.card()
    return [mode for mode in declaration.view_mode if mode != "card" or card is not None]


def views_offered(declaration: ModelViews, request: Request) -> list[str]:
    return view_mode_for(declaration, _Trimmer(declaration, request))


def _create(declaration: ModelViews, request: Request) -> dict[str, Any]:
    allowed = may_use_list(request, declaration.view, "POST")
    api = getattr(declaration.view, "api", None)
    if api and api.no_new:  # nobody's role, so it is what every person reads
        return {"allowed": allowed, "reason": api.no_new}
    if allowed:
        return {"allowed": True}
    # A model nobody creates through its page is not the role's doing, so no reason is given.
    if api and (api.read_only or not api.creates):
        return {"allowed": False}
    if api and api.adds_with:
        reason = reasons.missing(api.adds_with, "add one")
        return {"allowed": False, "reason": reason, "quiet": True}
    return {"allowed": False, "reason": reasons.not_allowed("create", declaration.model)}


def trimmed(declaration: ModelViews, request: Request) -> dict[str, Any]:
    trimmer = _Trimmer(declaration, request)
    more = trimmer.more_action()
    payload: dict[str, Any] = {
        "resource": {
            "model": declaration.model,
            "endpoint": declaration.endpoint,
            "route": declaration.route,
            "label": declaration.label,
        },
        "create": _create(declaration, request),
        "list": trimmer.trim(declaration.list, trimmer.visible[0]),
        "form": trimmer.trim(declaration.form, trimmer.visible[1]),
        "filters": trimmer.trim(declaration.filters, trimmer.filter_fields),
        "actions": trimmer.used_actions(),
    }
    card = trimmer.card()
    # A person who cannot see the card's title field is not offered the card view.
    payload["view_mode"] = view_mode_for(declaration, trimmer)
    for key, part in (
        ("card", card),
        ("workspace", trimmer.workspace(more)),
        ("workspace_parent", trimmer.workspace_parent()),
    ):
        if part is not None:
            payload[key] = part
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {"hash": digest, **payload}
