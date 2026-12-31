"""P07: the seeded role capabilities match the approved matrix, row for row.

MATRIX_MD is pasted verbatim from the "Approved starting defaults" table in
access-permissions-proposal.md (20 October 2026). EXPECTED_LEVELS restates, for each cell, the
level that cell maps to (see RoleCapability's docstring). Neither is derived from the code.
"""

import pytest

from base.accounts.models import Role, RoleCapability

pytestmark = pytest.mark.django_db

ROLE_KEYS = ["administrator", "developer", "operations", "functional_consultant"]

# (capability key, level of each role in ROLE_KEYS order), in table order.
EXPECTED_LEVELS = [
    ("view_inventory", ["all", "assigned", "assigned", "assigned"]),
    ("view_logs", ["all", "assigned", "assigned", "sanitized"]),
    ("manage_source", ["all", "assigned", "none", "none"]),
    ("deploy_nonprod", ["all", "assigned", "assigned", "none"]),
    ("initiate_prod_deploy", ["all", "request", "assigned", "none"]),
    ("approve_prod_change", ["all", "none", "none", "none"]),
    ("record_staging_acceptance", ["all", "assigned", "assigned", "assigned"]),
    ("trigger_backup", ["all", "assigned_nonprod", "assigned", "request"]),
    ("restore_new_nonprod", ["all", "assigned_nonprod", "assigned", "request"]),
    ("overwrite_prod", ["all", "request", "request", "none"]),
    ("download_prod_backup", ["all", "none", "none", "none"]),
    ("restart_service", ["all", "assigned_nonprod", "assigned", "request"]),
    ("container_shell", ["all", "assigned_nonprod", "assigned_nonprod", "none"]),
    ("postgres_console", ["all", "assigned_nonprod_readonly", "assigned_readonly", "none"]),
    ("host_terminal", ["all", "none", "none", "none"]),
    ("configure_access", ["all", "none", "none", "none"]),
]

MATRIX_MD = """
| View inventory/health | All | Assigned | Assigned | Assigned |
| View logs | All, sensitive reads controlled | Assigned technical logs | Assigned technical logs | Assigned sanitized summaries |
| Manage source/dependency definitions | Yes | Assigned | No by default | No |
| Deploy development/staging | Yes | Assigned | Assigned | No |
| Initiate production deployment | Yes | Request | Assigned, subject to approval policy | No |
| Approve technical production changes | Yes | No by default | No by default | No |
| Record staging functional acceptance | Yes | Yes | Yes | Assigned |
| Trigger backup | Yes | Non-production | Assigned | Request |
| Restore into a new non-production environment | Yes | Assigned non-production sources | Assigned, with production-data grant where needed | Request |
| Overwrite production / perform destructive migration | Yes, subject to operation gates | Request | Request | No |
| Download production backups / grant production data to staging | Yes | No by default | No by default | No |
| Restart Odoo service/container | Yes | Non-production | Assigned, subject to impact/maintenance rules | Request |
| Container terminal / Odoo shell | Yes | Assigned non-production | Assigned non-production | No |
| PostgreSQL console | Explicit selected DB identity | Assigned non-production, read-only role by default | Assigned read-only database role by default | No |
| Host terminal / whole-server reboot | Administrator only | No | No | No |
| Configure roles, assignments and credentials | Yes | No | No | No |
"""  # noqa: E501


# not in the matrix (0049, 0117)
M03_ADDED = ["discover_hosts", "adopt_inventory", "add_servers", "manage_servers"]
M06_ADDED = [
    "receive_alerts",
    "take_over_incidents",
    "mail_clear_history",
]  # later: not in the approved matrix
LATER = ["manage_connections", "add_clients"]  # decisions 0121, 0120


def matrix_rows() -> list[list[str]]:
    lines = MATRIX_MD.strip().splitlines()
    return [[c.strip() for c in line.strip("|").split("|")] for line in lines]


def test_matrix_fixture_is_16_capabilities_by_4_roles():
    rows = matrix_rows()
    assert len(rows) == len(EXPECTED_LEVELS) == 16
    assert all(len(row) == 5 for row in rows)


def test_seeded_role_capabilities_match_the_approved_matrix_row_for_row():
    seeded = {
        (rc.role.key, rc.capability): (rc.level, rc.note)
        for rc in RoleCapability.objects.select_related("role").exclude(
            capability__in=[*M03_ADDED, *M06_ADDED, *LATER]
        )
    }
    expected = {}
    for (capability, levels), row in zip(EXPECTED_LEVELS, matrix_rows(), strict=True):
        for key, level, cell in zip(ROLE_KEYS, levels, row[1:], strict=True):
            expected[(key, capability)] = (level, cell)
    assert len(expected) == 64
    assert seeded == expected  # same 64 cells: no missing, no extra, no changed one


def test_clear_history_defaults_to_administrators_only():
    levels = dict(
        RoleCapability.objects.filter(capability="mail_clear_history").values_list(
            "role__key", "level"
        )
    )
    assert levels == {
        "administrator": "all",
        "developer": "none",
        "operations": "none",
        "functional_consultant": "none",
    }


def test_receive_alerts_defaults_to_administrators_and_assigned_operations():
    levels = dict(
        RoleCapability.objects.filter(capability="receive_alerts").values_list("role__key", "level")
    )
    assert levels == {
        "administrator": "all",
        "developer": "none",
        "operations": "assigned",
        "functional_consultant": "none",
    }


def test_discovery_capabilities_are_administrator_only_until_an_administrator_raises_them():
    levels = {
        (rc.role.key, rc.capability): rc.level
        for rc in RoleCapability.objects.select_related("role").filter(capability__in=M03_ADDED)
    }
    assert levels == {
        (key, cap): ("all" if key == "administrator" else "none")
        for key in ROLE_KEYS
        for cap in M03_ADDED
    }


def test_four_staff_roles_exist_in_matrix_order():
    assert list(Role.objects.order_by("id").values_list("key", flat=True)) == ROLE_KEYS
