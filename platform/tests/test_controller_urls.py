"""Moving every module route into controllers changed no URL (MOD1 part 3, test b).

`data/urls_before.json` was taken from the tree before the move (every pattern flattened: path,
name, view, fixed kwargs). Only the sign-in route changed its view: it is now the controller's.
"""

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from django.urls import resolve

from .url_inventory import inventory

BEFORE = json.loads((Path(__file__).parent / "data" / "urls_before.json").read_text())
LOGIN = ["accounts/login/", "account_login"]
ADDED = (
    "api/v1/hooks/git/",  # the trigger link of a repository
    "api/v1/models/modules.module/",
    "api/v1/modules/",  # the Modules screen (MOD5 1a)
    "api/v1/models/configuration.setting/",  # the Configuration app (0174)
    "api/v1/monitoring/series/",  # the metric history (M06-2)
    "api/v1/monitoring/logs/",  # the Logs tab and its reads
    "api/v1/models/monitoring.",  # incidents, alert rules, windows and mutes (M06-3)
    "api/v1/models/tenancy.client/<int:pk>/actions/",  # client deactivate and reactivate (P4)
    "api/v1/models/deploy.deployment",  # the deploys of an environment
    "api/v1/models/audit.auditevent/",  # the Audit log screen (M06-4)
    "api/v1/models/vault.secret/",  # the Secrets screen (M06-4)
    "api/v1/mail/",  # the chatter
    "api/v1/models/mail.notification/",  # the inbox
    "api/v1/models/accounts.role/<int:pk>/actions/",  # Clear history, on models that had no action
    "api/v1/models/tenancy.project/<int:pk>/actions/",
    "api/v1/models/tenancy.environment/<int:pk>/actions/",
    "api/v1/models/mail_server.mailserver/",  # the Outgoing mail screen (M06-5)
    "api/v1/models/backup_storage.destination/",  # the places where backups are kept
    "api/v1/models/source.repository/",  # the repositories of a project
    "api/v1/models/source.branch/",  # their branches and commits
    "api/v1/models/source.commit/",
    "api/v1/models/source.environmentbranch/",  # the branch an environment follows
    "api/v1/settings/",  # the settings of one section
    "api/v1/models/backup.backup/",  # the backups of an environment
    "api/v1/server-setup/",  # what a server said to a look, for who manages servers
    "api/v1/session/sessions",  # the sessions of the signed-in person (SEC-13)
    "agent/v1/tasks/<str:task_id>/job-secrets",  # what a job on a server needs to know
)


def _norm(rows: list[list[Any]]) -> list[list[Any]]:
    rows = [json.loads(json.dumps(r)) for r in rows if r[:2] != LOGIN]  # tuples as lists
    return sorted(rows, key=lambda r: (r[0], str(r[1]), r[2], str(r[3])))


def test_every_url_name_path_and_view_is_unchanged():
    now = [r for r in inventory() if not r[0].startswith(ADDED)]
    all_rows = inventory()
    assert _norm(now) == _norm(BEFORE)
    assert [r for r in all_rows if r[:2] == LOGIN] != []  # still served, by the sign-in controller


def test_old_per_module_url_files_are_gone():
    for old in (
        "base.accounts.urls",
        "fleet.agents.urls",
        "fleet.operations.urls",
        "discovery.urls",
    ):
        assert importlib.util.find_spec(old) is None, old


def test_shell_catch_all_is_last_and_agent_fallback_follows_the_agent_routes():
    now = inventory()
    assert now[-1][1] == "shell"
    names = [r[1] for r in now]
    assert names.index("agent-fallback") > max(
        names.index(n) for n in names if n and n.startswith("agent-") and n != "agent-fallback"
    )


@pytest.mark.parametrize(
    ("url", "name"),
    [
        ("/accounts/login/", "account_login"),
        ("/accounts/2fa/trust/", None),
        ("/resources/1", "resource-redirect"),
    ],
)
def test_the_module_routes_win_over_allauth_for_their_paths(url, name):
    match = resolve(url)
    assert match.url_name == name
    if name == "account_login":
        assert "controllers" in match.func.__module__
