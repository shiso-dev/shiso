"""`base.accounts` and saved filters on files (MOD2 part 2a, decision 0161).

(a) screens, menu and access equal the snapshots taken from the Python declarations, apart from
the rename map and the approved message changes; (b) the files exist and the Python way is gone.
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from base.accounts import action_reasons as reasons
from base.tests.access_snapshot import people
from base.tests.accounts_snapshot import (
    ACCESS_FILE,
    MENU_FILE,
    RENAMES_FILE,
    VIEWS_FILE,
    access_snapshot,
    views_snapshot,
)
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as
from base.tests.tenancy_snapshot import (
    SERVERS_RENAMES,
    by_entry,
    dump,
    entries,
    renamed,
    renamed_menu,
)
from base.tests.test_permission_sources import show_control_services
from base.view_engine import access
from base.view_engine.registry import declarations

WRITE = bool(os.environ.get("SHISO_WRITE_SNAPSHOT"))
RENAMES = json.loads(RENAMES_FILE.read_text(encoding="utf-8"))


def _lists(node: Any) -> Any:
    if isinstance(node, list):
        yield node
    for child in (
        node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
    ):
        yield from _lists(child)


ROLE_COLUMNS = (
    ("view_inventory_label", "View projects"),
    ("manage_source_label", "Manage source"),
    ("add_clients_label", "Add clients and projects"),
    ("approve_prod_change_label", "Approve production"),
    ("view_logs_label", "View logs"),
    ("add_servers_label", "Add servers"),
    ("discover_hosts_label", "Run scans"),
    ("adopt_inventory_label", "Adopt databases"),
    ("receive_alerts_label", "Receive alerts"),
    ("take_over_incidents_label", "Take over incidents"),
    ("manage_servers_label", "Manage servers"),
    ("restart_service_label", "Control services"),
    ("manage_connections_label", "Manage connections and secrets"),
    ("mail_clear_history_label", "Clear history"),
)
ROLE_COLUMNS_HIDDEN = (
    "add_clients_label",
    "take_over_incidents_label",
    "manage_source_label",
    "add_servers_label",
    "manage_servers_label",
    "restart_service_label",
    "discover_hosts_label",
    "adopt_inventory_label",
    "manage_connections_label",
    "mail_clear_history_label",
)


NEW_PERMISSIONS = (
    (
        "view_inventory",
        "add_clients",
        "Add clients and projects",
        "Add new clients and projects. Whoever adds one gets the same role on it.",
    ),
    (
        "receive_alerts",
        "take_over_incidents",
        "Take over incidents",
        "Acknowledge an incident, to tell the others that you are looking into it.",
    ),
)


def test_the_views_equal_the_snapshot_after_the_rename_map():
    old = json.loads(VIEWS_FILE.read_text(encoding="utf-8"))
    expected, used = renamed(old, RENAMES)
    # `verbs` is now read from the model API, which also has two person actions no button names.
    expected["accounts.User"]["verbs"] += ["set_permission", "clear_permission"]
    # The Archived search filter (the `is_archived` convention) is newer than the snapshot.
    expected["accounts.User"]["filters"]["children"].append(
        {
            "_type": "Filter",
            "domain": [["is_archived", "=", True]],
            "key": "archived",
            "label": "Archived",
            "groups": "",
            "visible": None,
        }
    )
    # Two-step sign-in is for everyone (0181): the list filters on who has not set it up.
    expected["accounts.User"]["filters"]["children"].append(
        {
            "_type": "Filter",
            "domain": [["two_step_missing", "=", True]],
            "key": "two_step_missing",
            "label": "Two-step sign-in not set up",
            "groups": "",
            "visible": None,
        }
    )
    # The person's form says whether two-step sign-in is set up (0181); it follows the status.
    for children in _lists(expected["accounts.User"]["form"]):
        keys = [c.get("key") for c in children if isinstance(c, dict)]
        if "status" in keys:
            two_step = dict(children[keys.index("status")])
            two_step.update(field="two_step", key="two_step", label="Two-step sign-in")
            two_step.update(widget="text", start="Not set up")
            children.insert(keys.index("status") + 1, two_step)
    # `view_logs` moved to `monitoring` (decision 0170): it now follows the permissions of base.
    for children in _lists(expected["accounts.Role"]):
        keys = [c.get("key") for c in children if isinstance(c, dict)]
        if "view_logs" in keys and "approve_prod_change" in keys:
            logs = children.pop(keys.index("view_logs"))
            children.insert([c.get("key") for c in children].index("approve_prod_change") + 1, logs)
    # `receive_alerts` (M06-3) is shown now that incidents read it; it follows `view_logs`.
    for children in _lists(expected["accounts.Role"]):
        keys = [c.get("key") for c in children if isinstance(c, dict)]
        if "view_logs" in keys:
            alerts = dict(children[keys.index("view_logs")])
            alerts.update(
                field="receive_alerts",
                key="receive_alerts",
                label="Receive alerts",
                help="Be told when an environment or server in scope has an incident.",
            )
            children.insert(keys.index("view_logs") + 1, alerts)
    # Decisions 119 and 120: each new permission follows the one it stands beside.
    for after, key, label, help_text in NEW_PERMISSIONS:
        for children in _lists(expected["accounts.Role"]):
            keys = [c.get("key") for c in children if isinstance(c, dict)]
            if after in keys and "approve_prod_change" in keys:
                new = dict(children[keys.index(after)], field=key, key=key, label=label)
                new["help"] = help_text
                children.insert(keys.index(after) + 1, new)
    # `manage_source` is shown now that repositories read it; it stands before the approval.
    for children in _lists(expected["accounts.Role"]):
        keys = [c.get("key") for c in children if isinstance(c, dict)]
        if "approve_prod_change" in keys:
            source = dict(children[keys.index("approve_prod_change")])
            source.update(
                field="manage_source",
                key="manage_source",
                label="Manage source",
                help="Change which code repository and branch an environment uses.",
            )
            children.insert(keys.index("approve_prod_change"), source)
    expected["accounts.User"]["list"]["items"] = "people"  # the list names its records
    # The Roles list has a column for every permission a built feature reads.
    for children in _lists(expected["accounts.Role"]):
        by_field = {c.get("field"): c for c in children if isinstance(c, dict)}
        if "add_servers_label" in by_field:
            children[1:] = [
                by_field.get(field)
                or {**by_field["add_servers_label"], "field": field, "key": field, "label": label}
                for field, label in ROLE_COLUMNS
            ]
    # Hidden at first since the names of Settings stand beside the lists.
    hidden = {"accounts.User": ("username", "email"), "accounts.Role": ROLE_COLUMNS_HIDDEN}
    for name, fields in hidden.items():
        for column in expected[name]["list"]["children"]:
            column["optional"] = column["field"] in fields
    # `mail_clear_history` is new with the chatter; it comes last under Administration.
    for children in _lists(expected["accounts.Role"]):
        keys = [c.get("key") for c in children if isinstance(c, dict)]
        if "add_servers" in keys:
            clear = dict(children[keys.index("add_servers")])
            clear.update(
                field="mail_clear_history",
                key="mail_clear_history",
                label="Clear history",
                help="Delete all messages, notes, tracked changes and files of a record. "
                "A server needs the level All.",
            )
            children.insert(keys.index("add_servers") + 1, clear)
            # `manage_connections` is new with the test of a destination from a server (0121).
            connections = dict(
                clear,
                field="manage_connections",
                key="manage_connections",
                label="Manage connections and secrets",
                help="Test a backup destination from a server, which gives that server the login "
                "of the storage.",
            )
            children.insert(keys.index("discover_hosts"), connections)
    # `manage_servers` is new with the server setup; it stands after `add_servers`.
    for children in _lists(expected["accounts.Role"]):
        keys = [c.get("key") for c in children if isinstance(c, dict)]
        if "add_servers" in keys:
            manage = dict(children[keys.index("add_servers")])
            manage.update(
                field="manage_servers",
                key="manage_servers",
                label="Manage servers",
                help="Check and set up what a server does for SHISO. What a server says names "
                "everything on it, of every client.",
            )
            children.insert(keys.index("add_servers") + 1, manage)
    # `restart_service` is shown now that a page offers it, under a heading of its own.
    show_control_services(expected["accounts.Role"])
    assert dump(views_snapshot(declarations())) == dump(expected)
    assert entries(RENAMES)[0] == used, "rename entries that matched nothing"
    accounts = Path(__file__).resolve().parents[1] / "accounts"
    assert not (accounts / "views_ui.py").exists()
    assert {p.name for p in (accounts / "views").glob("*.xml")} == {
        "accounts_user_views.xml",
        "accounts_role_views.xml",
        "accounts_serviceaccount_views.xml",
        "accounts_menus.xml",
    }


@pytest.mark.django_db
def test_the_menu_equals_the_snapshot_after_the_rename_map_for_every_person(world):  # noqa: F811
    old = json.loads(MENU_FILE.read_text(encoding="utf-8"))
    expected, used = renamed_menu(old, RENAMES)
    expected, _ = renamed_menu(expected, SERVERS_RENAMES)  # Servers moved in part 2c-views
    trees = {
        name: api_as(user).get("/api/v1/navigation?version=2").json()
        for name, user in people(world).items()
    }
    assert dump(by_entry(trees)) == dump(by_entry(expected))
    assert used == entries(RENAMES)[1]


def test_the_settings_menu_is_xml_and_navigation_py_is_gone():
    accounts = Path(__file__).resolve().parents[1] / "accounts"
    assert not (accounts / "navigation.py").exists()
    assert (accounts / "views" / "accounts_menus.xml").is_file()


def test_invitations_and_service_accounts_are_proxy_models_with_their_own_rows():
    from base.accounts.models import AccountToken, Invitation, ServiceAccount, User

    # an invitation is a pending token (decision 0164, point 6), a service account a person row
    for proxy, key, table in (
        (Invitation, "invitation", AccountToken),
        (ServiceAccount, "serviceaccount", User),
    ):
        assert proxy._meta.proxy and proxy._meta.concrete_model is table
        model = f"accounts.{proxy.__name__}"
        assert access.model_ids()[f"base.model_accounts_{key}"] == model
        assert access.load().rows.get(model), f"no access row for {model}"


def test_admin_only_is_gone_from_base_accounts():
    accounts = Path(__file__).resolve().parents[1] / "accounts"
    found = [p.name for p in accounts.glob("*.py") if "admin_only" in p.read_text("utf-8")]
    assert not found


# The differences: these models answered `read` with None because the gate refused first; the
# table now answers it, with the text the gate gives (the route statuses are the same). A service
# account's edit and delete were "read only" for everyone; the table now answers a non-administrator
# first, with the administrator text (an administrator still gets "read only").
ADMIN_ONLY_READ = (
    "accounts.User",
    "accounts.Grant",
    "accounts.Invitation",
    "accounts.Role",
    "accounts.ServiceAccount",
    "accounts.ApiToken",
)


def after_the_files(old: dict[str, Any]) -> dict[str, Any]:
    new: dict[str, Any] = json.loads(json.dumps(old))
    for person, models in new.items():
        for model in ADMIN_ONLY_READ if person != "administrator" else ():
            assert models[model]["allows"]["read"] is None
            models[model]["allows"]["read"] = reasons.ADMINISTRATOR
        if person != "administrator":
            for operation in ("edit", "delete"):
                models["accounts.ServiceAccount"]["allows"][operation] = reasons.ADMINISTRATOR
    return new


@pytest.mark.django_db
def test_access_equals_the_snapshot(world):  # noqa: F811
    taken = access_snapshot(world)
    if WRITE:
        ACCESS_FILE.write_text(dump(taken), encoding="utf-8")
        return
    old = json.loads(ACCESS_FILE.read_text(encoding="utf-8"))
    assert json.loads(dump(taken)) == after_the_files(old)
