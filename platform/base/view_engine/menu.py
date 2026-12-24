"""Menu types and the menu itself: groups of items from the XML files, shown as Odoo shows them: an
item whose action has a model shows when the access rows give the person read on it; one whose
action has no model shows when its `groups` matches (decision 0162, point 4)."""

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from rest_framework.request import Request

from base.accounts.scoping import authority_of


def offers_new(declaration: Any, request: Request) -> bool:
    """The list shows New to this person: the API creates, the form has an input to fill and the
    person may add one. Operations are requested from an environment or a host, so their form has
    none and their list has no New, though the API can create one."""
    from base.view_engine import access
    from base.view_engine.declarations import Input, walk

    api = getattr(getattr(declaration, "view", None), "api", None)
    return bool(
        api
        and api.creates
        and not api.read_only
        and any(isinstance(node, Input) for node in walk(declaration.form))
        and access.load().refusal(declaration.model, "create", authority_of(request)) is None
    )


def new_label(declaration: Any) -> str:
    """The list's primary button, as the list page words it."""
    return declaration.create_label or f"New {declaration.form.label.lower()}"


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    route: str
    tag: str = ""
    model: str = ""
    parameters: tuple[tuple[str, str], ...] = ()
    # Lists reached from this item that have no menu item of their own (the Clients list); the
    # item stays lit there, so the page is not a dead end.
    child_routes: tuple[str, ...] = ()
    # Only for an action with no model: who sees it, as the access CSV's `permission` column
    # (blank, `administrator`, or `permission:level`). A model's access rows decide the others.
    groups: str = ""
    # The Lucide icon the top bar draws before the label (`web_icon` on the menuitem).
    icon: str = ""
    # The heading it sits under in its app's menu: the key and label of an actionless submenu.
    section: tuple[str, str] | None = None

    def action(self, request: Request) -> dict[str, Any]:
        if self.tag:
            return {"type": "client", "tag": self.tag, "parameters": dict(self.parameters)}
        from base.view_engine.registry import declarations

        declarations_ = declarations()
        declaration = next((d for d in declarations_.values() if d.route == self.route), None)
        workspace = declaration.workspace if declaration else None
        routes = [
            *([declarations_[workspace.model].route] if workspace else []),
            *self.child_routes,
        ]
        creates = offers_new(declaration, request)
        return {
            "type": "window",
            "model": declaration.model if declaration else self.model,
            "views": list(declaration.view_mode) if declaration else ["list", "form"],
            "creates": creates,
            **({"create_label": new_label(declaration)} if creates else {}),
            "parameters": dict(self.parameters),
            # Lists that open inside this item's workspace belong to this menu item.
            **({"child_routes": routes} if routes else {}),
            # What their first frame needs before any data arrives: the title, New's place.
            **(
                {
                    "child_lists": [
                        {
                            "route": d.route,
                            "label": d.label,
                            "creates": (child := offers_new(d, request)),
                            "create_label": new_label(d) if child else "",
                            # Opens inside this item's workspace: its title has the item above it.
                            "nested": bool(
                                workspace and d.route == declarations_[workspace.model].route
                            ),
                        }
                        for route in routes
                        if (
                            d := next((d for d in declarations_.values() if d.route == route), None)
                        )
                    ]
                }
                if routes
                else {}
            ),
        }

    def allowed(self, request: Request) -> bool:
        from base.view_engine import access

        ctx = authority_of(request)
        if not self.model:  # an action with no model
            permission, _, level = self.groups.partition(":")
            return access.who_passes(permission, level, ctx)
        return access.load().refusal(self.model, "read", ctx) is None


@dataclass(frozen=True)
class Group:
    key: str
    label: str
    items: tuple[Item, ...]
    order: int = 50
    icon: str = ""


NAVIGATION = (
    Group(
        "attention",
        "Attention",
        (Item("attention", "Attention", "/attention", tag="attention", icon="triangle-alert"),),
        0,
        "triangle-alert",
    ),
    Group(
        "account",
        "Account",
        (Item("preferences", "Preferences", "/preferences", tag="preferences"),),
        110,
    ),
)


def declared_groups() -> Iterator[Group]:
    from base.view_engine import xml_views

    yield from NAVIGATION
    yield from xml_views.load().groups


def icon_of(entry: Group | Item) -> dict[str, str]:
    return {"icon": entry.icon} if entry.icon else {}


def section_of(item: Item) -> dict[str, dict[str, str]]:
    if not item.section:
        return {}
    key, label = item.section
    return {"section": {"key": key, "label": label}}


def navigation_for(request: Request, version: int = 2) -> dict[str, Any]:
    groups: dict[str, dict[str, Any]] = {}
    order: dict[str, int] = {}
    for group in declared_groups():
        order[group.key] = group.order
        for item in group.items:
            if not item.allowed(request):
                continue
            app = groups.setdefault(
                group.key,
                {"key": group.key, "label": group.label, "items": [], **icon_of(group)},
            )
            app["items"].append(
                {
                    "key": item.key,
                    "label": item.label,
                    "route": item.route,
                    "action": item.action(request),
                    **icon_of(item),
                    **section_of(item),
                }
            )
    apps = sorted(groups.values(), key=lambda app: order[app["key"]])
    if version == 1:
        legacy = []
        for app in apps:
            items = []
            for item in app["items"]:
                if item["action"].get("tag") == "attention":
                    items.append({"key": "overview", "label": "Overview", "route": "/"})
                elif item["action"]["type"] == "window":
                    items.append({key: item[key] for key in ("key", "label", "route")})
            if items:
                legacy.append({"key": app["key"], "label": app["label"], "items": items})
        digest = hashlib.sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest()
        return {"hash": digest, "apps": legacy}
    payload = {"version": 2, "apps": apps}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {"hash": digest, **payload}
