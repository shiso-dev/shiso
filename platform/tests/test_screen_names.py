"""Names on the screens: a Roles column for every permission, links where a list shows an
environment or a project, one name for Outgoing mail, and mail filters that say what they filter."""

from typing import Any

from base.accounts import level_sets
from base.view_engine import xml_views
from base.view_engine.declarations import walk


def model(name: str):
    return xml_views.load().models[name]


def columns(name: str) -> dict[str, Any]:
    return {node.field: node for node in walk(model(name).list) if hasattr(node, "field")}


def test_the_roles_list_has_a_column_for_every_permission():
    found = columns("accounts.Role")
    missing = [key for key in level_sets.READ_BY_FEATURES if f"{key}_label" not in found]
    assert not missing
    for key in level_sets.READ_BY_FEATURES:
        assert found[f"{key}_label"].label == level_sets.CAPABILITY_LABELS[key]


def test_the_settings_lists_hide_at_first_what_does_not_fit_beside_their_names():
    hidden = {
        "accounts.User": {"username", "email"},
        "accounts.Role": {
            "add_servers_label",
            "manage_servers_label",
            "discover_hosts_label",
            "adopt_inventory_label",
            "add_clients_label",
            "take_over_incidents_label",
            "mail_clear_history_label",
            "manage_connections_label",
            "manage_source_label",
            "restart_service_label",
        },
        "modules.Module": {"author", "origin"},
    }
    for name, fields in hidden.items():
        found = {field for field, node in columns(name).items() if node.optional}
        assert found == fields, name


def test_lists_link_their_environment_and_project():
    for name in ("monitoring.AlertRecipient", "monitoring.MaintenanceWindow"):
        found = columns(name)
        for field, route in (("environment", "/environments"), ("project", "/projects")):
            node = found[f"{field}_name"]
            assert (node.widget, node.route, node.reference_id) == ("reference", route, field), name


def test_outgoing_mail_has_one_name():
    server = model("mail_server.MailServer")
    menu = [
        item.label
        for group in xml_views.load().groups
        for item in group.items
        if item.route == server.route
    ]
    assert [*menu, server.label] == ["Outgoing mail", "Outgoing mail"]
