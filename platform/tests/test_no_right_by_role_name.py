"""No new right hangs on the name of a role. The files that still do are listed, with how often, in
`data/role_name_not_done.json`: a new use fails, and so does an entry that is no longer needed. The
list only shrinks: it never holds more than `CEILING` below."""

import ast
import csv
import io
import json
import re
from collections.abc import Iterator
from pathlib import Path

PLATFORM = Path(__file__).parents[1]
WEB = PLATFORM.parent / "web" / "src"
NOT_DONE = Path(__file__).parent / "data" / "role_name_not_done.json"

NAMES = {"is_administrator", "IsAdministrator", "ADMINISTRATOR", "is_superuser", "is_staff"}
ROLE_TEXTS = {"administrator", "functional_consultant"}
ROLE_CODES = ROLE_TEXTS | {"developer", "operations"}
LEVEL_NAMES = {
    "none", "all", "assigned", "assigned_nonprod", "assigned_readonly", "request", "sanitized",
    "assigned_nonprod_readonly",
}  # fmt: skip
LEVEL_CONSTANTS = {"NONE", "ALL", "ASSIGNED", "REQUEST"}
# Where the role names stay: the roles themselves, the first administrator, migrations, tests.
ALLOWED = {
    "base/accounts/models/common.py",
    "base/accounts/models/__init__.py",
    "base/accounts/management/commands/setup_admin.py",
    "base/accounts/management/commands/restore_administrator_role.py",
    "base/data/configuration_setting_data.xml",
}
# The engine, which alone may group level names.
ENGINE = {
    "base/accounts/permission_files.py",
    "base/accounts/level_sets.py",
    "base/accounts/authority.py",
}
# Access rows with no permission: every signed-in person; the record rules and the actions of the
# model decide the rest.
OPEN_ROWS = {
    "access_savedfilter_everyone": "a person's own filters",
    "access_destination_everyone": "the names of the backup destinations of their records",
    "access_deployment_everyone": "deployments in their scope; each action checks its right",
    "access_resource_everyone": "found items in their scope; adoption checks its right",
    "access_relation_everyone": "links between found items in their scope",
    "access_driftproposal_everyone": "proposals in their scope; adoption checks its right",
    "access_operation_everyone": "operations in their scope; each action checks its right",
    "access_notification_everyone": "a person's own notifications",
    "access_alertmute_everyone": "a person's own mutes",
    "access_repository_everyone": "repositories of their projects",
    "access_branch_everyone": "branches of their projects",
    "access_commit_everyone": "commits of their projects",
    "access_environmentbranch_everyone": "the branch of their environments",
}


def skipped(path: Path) -> bool:
    parts = set(path.parts)
    return bool(parts & {"tests", "migrations", "node_modules", "__pycache__", "static", "test"})


def product(root: Path, *suffixes: str) -> Iterator[tuple[str, Path]]:
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.suffix in suffixes and not skipped(relative) and ".test." not in path.name:
            yield relative.as_posix(), path


def identifier(node: ast.AST) -> str:
    for field in ("id", "attr", "arg", "name"):
        value = getattr(node, field, None)
        if isinstance(value, str):
            return value
    return ""


def level_set(node: ast.AST) -> bool:
    """A set, tuple or list of level names; one name is enough for a set."""
    if not isinstance(node, (ast.Set, ast.Tuple, ast.List)):
        return False
    if len(node.elts) < (1 if isinstance(node, ast.Set) else 2):
        return False
    return all(
        (isinstance(e, ast.Constant) and e.value in LEVEL_NAMES) or identifier(e) in LEVEL_CONSTANTS
        for e in node.elts
    )


def about_a_role(node: ast.AST) -> bool:
    """A comparison or filter of a role's code."""
    if isinstance(node, ast.keyword):
        return bool(node.arg) and node.arg.startswith(("role__key", "role_key"))
    if not isinstance(node, ast.Compare):
        return False
    sides = [node.left, *node.comparators]
    texts = {n.value for s in sides for n in ast.walk(s) if isinstance(n, ast.Constant)}
    return bool(texts & {"developer", "operations"}) and any(
        "role" in ast.unparse(s) for s in sides
    )


def python_uses(text: str, engine: bool) -> int:
    found = 0
    for node in ast.walk(ast.parse(text)):
        if identifier(node) in NAMES:
            found += 1
        elif isinstance(node, ast.Constant) and node.value in ROLE_TEXTS:
            found += 1
        elif about_a_role(node) or (not engine and level_set(node)):
            found += 1
    return found


def known_who(value: str) -> bool:
    return all(
        item in ("", "user", "everywhere") or re.fullmatch(r"\w+:\w+", item)
        for item in (v.strip() for v in value.split(","))
    )


def xml_uses(text: str) -> int:
    found = re.findall(r'groups="([^"]*)"|<field name="groups">([^<]*)</field>', text)
    return sum(not known_who(a or b) for a, b in found)


def csv_uses(text: str) -> int:
    return sum(
        not (r["permission"] == "everywhere" or r["permission"] not in ROLE_CODES | {"user"})
        for r in csv.DictReader(io.StringIO(text))
    )


def web_uses(text: str) -> int:
    return len(re.findall(r'"(?:administrator|functional_consultant)"|is_administrator', text))


def uses() -> dict[str, int]:
    found = {}
    for name, path in product(PLATFORM, ".py", ".xml", ".csv"):
        if name in ALLOWED or name.endswith(("accounts_role_data.xml", "rolecapability_data.xml")):
            continue
        if path.suffix == ".csv" and path.name != "ir.model.access.csv":
            continue
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".py":
            count = python_uses(text, name in ENGINE)
        else:
            count = xml_uses(text) if path.suffix == ".xml" else csv_uses(text)
        if count:
            found[name] = count
    web = list(product(WEB, ".ts", ".tsx"))
    assert web, f"no web source under {WEB}"
    for name, path in web:
        if count := web_uses(path.read_text(encoding="utf-8")):
            found[f"web/src/{name}"] = count
    return found


def test_no_right_hangs_on_the_name_of_a_role():
    found = uses()
    listed = json.loads(NOT_DONE.read_text(encoding="utf-8"))
    differs = {
        name: f"{found.get(name, 0)} uses, listed {listed.get(name, 0)}"
        for name in found.keys() | listed.keys()
        if found.get(name, 0) != listed.get(name, 0)
    }
    assert not differs, json.dumps(differs, indent=1, sort_keys=True)


def test_the_list_of_files_not_yet_done_only_shrinks():
    listed = json.loads(NOT_DONE.read_text(encoding="utf-8"))
    grown = {n: c for n, c in listed.items() if c > CEILING.get(n, 0)}
    assert not grown


def test_the_scan_sees_each_kind_of_use():
    assert python_uses("if ctx.is_administrator: pass", False) == 1
    assert python_uses("Grant.objects.filter(role__key=code)", False) == 1
    assert python_uses("ok = role.key == 'operations'", False) == 1
    assert python_uses("LEVELS = frozenset({'all', 'assigned'})", False) == 1
    assert python_uses("ok = ctx.holds(P, 'all')", False) == 0
    assert xml_uses('<page groups="administrator"/>') == 1
    assert xml_uses('<page groups="everywhere,view_logs:all,user"/>') == 0
    assert web_uses('role === "administrator"') == 1


def test_every_access_row_without_a_permission_is_on_the_named_list():
    found = set()
    for _, path in product(PLATFORM, ".csv"):
        if path.name == "ir.model.access.csv":
            rows = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8")))
            found |= {r["id"] for r in rows if not r["permission"]}
    assert found == set(OPEN_ROWS)


def signed_in_only() -> set[str]:
    """The addresses of the API whose only gate is that somebody is signed in."""
    from django.urls import get_resolver
    from rest_framework.permissions import IsAuthenticated
    from rest_framework.views import APIView

    from base.accounts.permissions import IsAuthenticated as SignedIn

    found = set()

    def walk(patterns: list) -> None:
        for pattern in patterns:
            if hasattr(pattern, "url_patterns"):
                walk(pattern.url_patterns)
                continue
            view = getattr(pattern.callback, "cls", None) or getattr(
                pattern.callback, "view_class", None
            )
            if view and issubclass(view, APIView):
                gates = set(view.permission_classes)
                if gates and gates <= {IsAuthenticated, SignedIn}:
                    found.add(f"{view.__module__}.{view.__name__}")

    walk(get_resolver().url_patterns)
    return found


def test_no_new_address_is_open_to_everyone_signed_in():
    assert signed_in_only() == SIGNED_IN_ONLY


# The frame, a person's own things, and what asks the access rows of the record itself.
SIGNED_IN_ONLY = {
    "base.accounts.api.RolesView",
    "base.accounts.own_sessions.OwnSessionView",
    "base.accounts.own_sessions.OwnSessionsView",
    "base.accounts.session_api.SessionActivityView",
    "base.accounts.trust_views.ForgetTrustedBrowsersView",
    "base.accounts.trust_views.TrustedBrowserView",
    "base.accounts.trust_views.TrustedBrowsersView",
    "base.view_engine.api.ViewsView",
    "base.view_engine.csv_export.CsvExportView",
    "base.view_engine.preferences.ColumnPreferencesView",
    "mail.preferences_api.NotificationPreferenceView",
    "mail.thread_api.AttachmentsView",
    "mail.thread_api.FileView",
    "mail.thread_api.FollowerView",
    "mail.thread_api.FollowersView",
    "mail.thread_api.MentionsView",
    "mail.thread_api.MessageView",
    "mail.thread_api.MessagesView",
    "monitoring.logs_api.ContextView",
    "monitoring.logs_api.ExportView",
    "monitoring.logs_api.LogsView",
    "monitoring.logs_api.SourcesView",
    "server_config.api.ServerSetupTextView",
    "shiso.attention.AttentionView",
    "shiso.client_actions.ClientActionView",
    "shiso.interface_preferences.InterfacePreferencesView",
    "shiso.interface_preferences.NavigationEntriesView",
    "shiso.interface_preferences.NavigationEntryView",
    "shiso.navigation.NavigationView",
    "shiso.search.SearchView",
    "shiso.server_errors.ServerErrorView",
}
# What each file had when this test entered.
CEILING: dict[str, int] = {
    "backup/security/backup_backup_security.xml": 2,
    "backup/security/backup_repository_security.xml": 1,
    "backup/shell.py": 2,
    "backup/views/backup_menus.xml": 1,
    "base/accounts/action_checks.py": 14,
    "base/accounts/action_reasons.py": 1,
    "base/accounts/api.py": 2,
    "base/accounts/authority.py": 10,
    "base/accounts/inventory_actions.py": 2,
    "base/accounts/person_permissions.py": 3,
    "base/accounts/read_api.py": 2,
    "base/accounts/role_api.py": 2,
    "base/accounts/role_levels.py": 3,
    "base/accounts/role_settings.py": 2,
    "base/accounts/scoping.py": 3,
    "base/accounts/security/accounts_apitoken_security.xml": 1,
    "base/accounts/security/accounts_grant_security.xml": 1,
    "base/accounts/security/accounts_invitation_security.xml": 1,
    "base/accounts/security/accounts_role_security.xml": 1,
    "base/accounts/security/accounts_serviceaccount_security.xml": 1,
    "base/accounts/security/accounts_user_security.xml": 1,
    "base/accounts/security/ir.model.access.csv": 6,
    "base/accounts/services.py": 20,
    "base/accounts/session_api.py": 2,
    "base/accounts/views/accounts_menus.xml": 1,
    "base/audit/security/ir.model.access.csv": 1,
    "base/backup_storage/api.py": 1,
    "base/backup_storage/security/backup_storage_destination_security.xml": 1,
    "base/backup_storage/security/ir.model.access.csv": 1,
    "base/configuration/record_settings.py": 1,
    "base/configuration/security/ir.model.access.csv": 2,
    "base/mail_server/security/ir.model.access.csv": 1,
    "base/modules/description.py": 3,
    "base/modules/security/ir.model.access.csv": 1,
    "base/shell.py": 2,
    "base/shell_parts.py": 4,
    "base/tenancy/security/ir.model.access.csv": 3,
    "base/tenancy/security/tenancy_client_security.xml": 1,
    "base/tenancy/security/tenancy_environment_security.xml": 1,
    "base/tenancy/security/tenancy_project_security.xml": 1,
    "base/tenancy/views/tenancy_project_views.xml": 1,
    "base/vault/security/ir.model.access.csv": 1,
    "base/view_engine/access.py": 8,
    "base/view_engine/model_api.py": 2,
    "base/view_engine/saved_filters.py": 5,
    "base/view_engine/shell.py": 1,
    "base/view_engine/trimming.py": 2,
    "deploy/security/deploy_deployment_security.xml": 1,
    "deploy/views/deploy_menus.xml": 1,
    "discovery/adoption.py": 6,
    "discovery/api.py": 2,
    "discovery/extensions.py": 3,
    "discovery/host_clients.py": 1,
    "discovery/resource_fields.py": 1,
    "discovery/security/discovery_candidate_security.xml": 1,
    "discovery/security/discovery_driftproposal_security.xml": 1,
    "discovery/security/discovery_relation_security.xml": 1,
    "discovery/security/discovery_resource_security.xml": 1,
    "discovery/shell.py": 2,
    "discovery/views/agents_host_views.xml": 1,
    "discovery/visibility.py": 3,
    "fleet/agents/action_checks.py": 7,
    "fleet/agents/api.py": 1,
    "fleet/agents/operation_recovery.py": 2,
    "fleet/agents/security/ir.model.access.csv": 1,
    "fleet/agents/services.py": 6,
    "fleet/operations/approvals.py": 4,
    "fleet/operations/audit_api.py": 2,
    "fleet/operations/decisions.py": 1,
    "fleet/operations/lease_api.py": 2,
    "fleet/operations/leases.py": 2,
    "fleet/operations/read_api.py": 6,
    "fleet/operations/security/operations_operation_security.xml": 1,
    "fleet/operations/services.py": 4,
    "fleet/shell.py": 2,
    "mail/access.py": 2,
    "mail/clear_history.py": 1,
    "mail/thread_api.py": 1,
    "monitoring/incident_api.py": 1,
    "monitoring/logs/relay.py": 3,
    "monitoring/recipients.py": 1,
    "monitoring/security/ir.model.access.csv": 5,
    "monitoring/security/monitoring_incident_security.xml": 1,
    "monitoring/views/agents_host_views.xml": 1,
    "server_config/checks.py": 1,
    "shiso/server_errors.py": 1,
    "shiso/settings.py": 1,
    "source/api.py": 3,
    "source/security/source_branch_security.xml": 1,
    "source/security/source_commit_security.xml": 1,
    "source/security/source_environmentbranch_security.xml": 1,
    "source/security/source_repository_security.xml": 1,
    "source/views/source_menus.xml": 1,
    "web/src/api/start-data.ts": 2,
    "web/src/components/Shell.tsx": 1,
    "web/src/components/views/AccessGrants.tsx": 1,
    "web/src/features/design/page.tsx": 1,
    "web/src/test-data.ts": 1,
}
