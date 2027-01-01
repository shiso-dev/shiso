"""A stable JSON form of declarations and menus, for the 'same screens' snapshot (MOD2 part 1a)."""

import dataclasses
import hashlib
import json
from pathlib import Path
from typing import Any

DATA = Path(__file__).parent / "data"
TENANCY_MODELS = ("tenancy.Client", "tenancy.Project", "tenancy.Environment")
# Servers is `fleet`'s group now (part 2c-views); old menu snapshots rename it with this map.
SERVERS_RENAMES = json.loads(
    (DATA.parents[2] / "fleet" / "tests" / "data" / "agents_renames.json").read_text(
        encoding="utf-8"
    )
)


def plain(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            "_type": type(value).__name__,
            # `source` (path:line of the XML) is where a node came from, not what it declares.
            **{
                f.name: plain(getattr(value, f.name))
                for f in dataclasses.fields(value)
                # nor are the labels and looks the model gives, or an attribute left unset
                if f.name != "source"
                and (f.name not in ("labels", "looks") or type(value).__name__ == "GroupBy")
                and (
                    f.name
                    not in (
                        "items",
                        "hide",
                        "tab",
                        "create",
                        "route_field",
                        "confirm_fields",
                        "tag",
                        "tag_widget",
                    )
                    or getattr(value, f.name)
                )
                # of a related list only; a workspace's `rank` is always shown
                and (
                    f.name not in ("table", "rank")
                    or type(value).__name__ == "Workspace"
                    or getattr(value, f.name)
                )
            },
        }
    if isinstance(value, type):
        return f"{value.__module__}.{value.__qualname__}"
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)  # `weight=2` and `weight=2.0` are the same declaration
    return value


# tabs added since: `monitoring`'s on an environment, `source`'s
# (repositories, code), and the project's environments
ADDED_TABS = (
    "health_tab",
    "logs_tab",
    "incidents_tab",
    "repositories",
    "code",
    "environments",
    "settings",
)
# the environment's columns, filter and line added since, and the client's counter of environments
ADDED_PARTS = (
    "server_answer",
    "alert",
    "health_status",
    "open_incidents",
    "environment_health",
    "not_checked",
    "environment_problems",
    "odoo_version",
    "client_email",
    "client.environments",
    "server_setup",  # `server_config`'s fields of an environment and a server
    "agent_permissions",
)
# and its actions, with the chatter's Clear history
ADDED_ACTIONS = (
    "clear_history",
    "set_up_server",
    "change_server_setup",
    "allow_operations",
    "deal_with",
)
# the rows `backup` adds to a database, the one `source` adds to an operation, and "Dealt with"
ADDED_FIELDS = (
    "odoo_enterprise",
    "same_odoo_id",
    "repository_status",
    "dealt_with_at",
    "dealt_with_by",
    "dealt_with_note",
)
ADDED_FILTERS = ("resource", "within_project")  # the Operations tabs of a resource and a project
SPLIT_GROUPS = ("enrolment", "timing", "sharing")  # the forms' second columns


def without_added_parts(node: Any) -> Any:
    """The screens as the snapshots knew them: without the tabs and rows that other modules
    add, without the records an address can name (`test_code_screens.py`), without the Operations
    of a resource and a project (`test_operations_of_a_record.py`), without the chatter and its
    Clear history action (`test_chatter.py`), and with a form's second column folded back into the
    group it was split from."""
    if isinstance(node, list):
        out: list[Any] = []
        for item in (without_added_parts(n) for n in node if not is_added(n)):
            if isinstance(item, dict) and item.get("key") in SPLIT_GROUPS:
                out[-1] = {**out[-1], "children": [*out[-1]["children"], *item["children"]]}
            else:
                out.append(item)
        return out
    if isinstance(node, dict):
        # `group`: which filters mean "or" (test_statusor.py)
        added = ("clear_history", "address_filters", "group")
        empty = (
            "help_field",
            "input_field",
            "final",
        )  # later keys: left out only where nothing is set
        return {
            k: without_added_parts(v)
            for k, v in node.items()
            if k not in added and (v or k not in empty)
        }
    return node


def is_added(node: Any) -> bool:
    if not isinstance(node, dict):
        return node in ADDED_ACTIONS
    kind = str(node.get("_type") or node.get("type")).lower()  # a declaration, or the wire
    if kind == "tab":
        filters = {n.get("target_filter") for n in node.get("children", ())}
        return node.get("key") in ADDED_TABS or bool(filters & set(ADDED_FILTERS))
    if kind == "field":
        return node.get("key") in ADDED_FIELDS or node.get("key") in ADDED_PARTS
    if kind == "header":  # one that is there only for the Clear history of the chatter
        return all(is_added(n) for n in node.get("children", ())) and bool(node.get("children"))
    return kind == "chatter" or node.get("key") in (*ADDED_ACTIONS, *ADDED_PARTS)


# what a card says since the snapshots: how the record is now, and an environment's type beside it
SETTLED_CARDS = {
    "tenancy.Environment": {
        "statuses": "health_status",
        "tag": "kind",
        "tag_widget": "environment_type",
    },
    "tenancy.Project": {"statuses": "environment_health"},
}


def settle_cards(expected: dict[str, Any]) -> None:
    for model, changed in SETTLED_CARDS.items():
        if card := expected.get(model, {}).get("card"):
            card.update(changed)


def views_snapshot(declarations: dict[str, Any]) -> dict[str, Any]:
    return {model: without_added_parts(plain(declarations[model])) for model in TENANCY_MODELS}


ADDED_MENU_ITEMS = {  # after the snapshot
    "base.modules_module_menu",
    "base.configuration_setting_menu",
    "base.vault_secret_menu",
    "base.audit_auditevent_menu",
    "monitoring.monitoring_incident_menu",
    "monitoring.monitoring_delivery_menu",
    "monitoring.monitoring_alertrule_menu",
    "monitoring.monitoring_channel_menu",
    "monitoring.monitoring_alertrecipient_menu",
    "monitoring.monitoring_maintenancewindow_menu",
    "base.mail_server_mailserver_menu",
    "mail.mail_notification_menu",
    "backup.backup_menu_backups",
    "source.source_menu_code",
    "deploy.deploy_menu_deployments",
    "base.tenancy_client_menu",  # Clients had no entry of its own before the app switcher
}


def without_icons(apps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The menu as the snapshots knew it, before menu items carried an icon and a window
    action said whether its model offers New (`creates`, `child_lists`)."""

    def action(item: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in item["action"].items() if k not in ("creates", "child_lists")}

    return [
        {
            **{k: v for k, v in app.items() if k != "icon"},
            "items": [
                {k: (action(i) if k == "action" else v) for k, v in i.items() if k != "icon"}
                for i in app["items"]
            ],
        }
        for app in apps
    ]


def by_entry(trees: dict[str, Any]) -> dict[str, Any]:
    """What each person is offered, whatever app and heading holds it: since the snapshots, menus
    moved into apps, and only keys of apps, labels and grouping may differ."""

    def settled(item: dict[str, Any]) -> dict[str, Any]:
        action = dict(item["action"])
        if "child_routes" in action:
            # the Clients list is its own entry now, and `source` adds the Repositories list
            moved = ("/clients", "/repositories", "/branches", "/commits")
            action["child_routes"] = [r for r in action["child_routes"] if r not in moved]
        return {**{k: v for k, v in item.items() if k != "section"}, "action": action}

    return {
        person: {
            item["key"]: settled(item)
            for app in without_icons(tree["apps"] if isinstance(tree, dict) else tree)
            for item in app["items"]
            if item["key"] not in ADDED_MENU_ITEMS
        }
        for person, tree in trees.items()
    }


def dump(value: Any) -> str:
    return json.dumps(value, indent=1, sort_keys=True) + "\n"


def groups_for_permission(node: Any) -> Any:
    """A snapshot from before part 2c-views says `permission: may_adopt`; it is now `groups`."""
    if isinstance(node, list):
        return [groups_for_permission(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {k: groups_for_permission(v) for k, v in node.items()}
    if "permission" in out:
        out["groups"] = {"may_adopt": "adopt_inventory:assigned", "": ""}[out.pop("permission")]
    return out


def renamed(old: dict[str, Any], renames: dict[str, Any]) -> tuple[dict[str, Any], set[str]]:
    """The part 1a view snapshot with its node keys renamed per view; also the entries used."""
    used: set[str] = set()

    def walk(node: Any, view: str, table: dict[str, str]) -> Any:
        if isinstance(node, list):
            return [walk(item, view, table) for item in node]
        if not isinstance(node, dict):
            return node
        out = {k: walk(v, view, table) for k, v in node.items()}
        if node.get("_type") not in (None, "GroupBy", "Filter") and node.get("key") in table:
            used.add(f"{view}:{node['key']}")
            out["key"] = table[node["key"]]
        return out

    result = {}
    for model, declaration in groups_for_permission(old).items():
        result[model] = dict(declaration)
        for root in ("list", "form"):
            view = declaration[root]["key"]
            result[model][root] = walk(declaration[root], view, renames["views"].get(view, {}))
    return result, used


def renamed_menu(old: dict[str, Any], renames: dict[str, Any]) -> tuple[dict[str, Any], set[str]]:
    used: set[str] = set()
    result: dict[str, Any] = {}
    for role, tree in old.items():
        apps = []
        for app in tree["apps"]:
            entry = renames["menu"].get(app["key"])
            if entry is not None:
                used.add(app["key"])
                items = []
                for item in app["items"]:
                    new = entry["items"].get(item["key"])
                    if new:
                        used.add(f"{app['key']}:{item['key']}")
                    items.append({**item, "key": new or item["key"]})
                app = {**app, "key": entry["key"], "items": items}
            apps.append(app)
        payload = {"version": 2, "apps": apps}  # the hash covers the keys, so it changes too
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        result[role] = {"hash": digest, **payload}
    return result, used


def entries(renames: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Every entry of the map, as `view:old` and (for menus) `group` or `group:old`."""
    views = {f"{view}:{old}" for view, table in renames["views"].items() for old in table}
    menus = set(renames["menu"]) | {
        f"{key}:{old}" for key, entry in renames["menu"].items() for old in entry["items"]
    }
    return views, menus
