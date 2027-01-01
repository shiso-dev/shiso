"""What higher modules add to lower modules' models and screens (decision 0163).

Each test shows the part a higher module adds (discovery, fleet, workflows) reaching the lower
module's screen or check, by inheritance, not by a hook: an add that is missing would fail it.
"""

import re
from pathlib import Path

import pytest
from django.conf import settings

from base.audit.services import _redact
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.view_engine.declarations import Tab
from base.view_engine.registry import declarations
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_host

pytestmark = pytest.mark.django_db

HOOK_WORDS = [  # the hooks of MOD1 part 2, built from pieces so this file does not name them
    "Sl" + "ot",
    "register_" + "attention_counts",
    "register_" + "host_scope",
    "register_" + "audit_target",
    "register_" + "detail_keys",
    "host_" + "scanned",
    "tenancy import " + "hooks",
    "tenancy.hooks",
    "agents.hooks",
    "operations.hooks",
    "base.hooks",
]


def test_no_hook_name_is_left_in_the_platform():
    root = Path(settings.BASE_DIR)
    pattern = re.compile("|".join(rf"{re.escape(word)}" for word in HOOK_WORDS))
    found = [
        f"{path.relative_to(root)}:{n}"
        for path in root.rglob("*.py")
        if "node_modules" not in path.parts and ".venv" not in path.parts
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line) and path.name != "test_module_hooks.py"
    ]
    assert found == []
    assert not [
        p
        for p in (
            "base/hooks.py",
            "base/tenancy/hooks.py",
            "fleet/agents/hooks.py",
            "fleet/operations/hooks.py",
        )
        if (root / p).exists()
    ]


def test_environment_page_parts_come_from_discovery_and_fleet(world):
    env = world.envs["A1-stg"]
    body = api_as(make_admin()).get(f"/api/v1/models/tenancy.environment/{env.pk}").json()
    assert body["summary"] == {
        "runtime": None,
        "databases": [],
        "observation": {"observed_at": None, "freshness": "unknown", "complete": False},
        "latest_operation": None,
    }
    assert body["runtime_sharing"] is None and body["server_sharing"] is None


def test_environment_detail_shows_a_discovered_runtime(world):
    host = make_host("hook-host")
    seed_resource(host, "hook-runtime", world.envs["A1-stg"])
    body = (
        api_as(make_admin())
        .get(f"/api/v1/models/tenancy.environment/{world.envs['A1-stg'].pk}")
        .json()
    )
    names = {r["name"] for r in body["summary"]["databases"]} | {
        (body["summary"]["runtime"] or {}).get("name")
    }
    assert names - {None}


def test_host_screens_show_scans_and_client_summary():
    host = make_host("hook-scanned")
    rows = api_as(make_admin()).get("/api/v1/models/agents.host/").json()["results"]
    row = next(r for r in rows if r["id"] == host.pk)
    assert row["scanned"] is False
    assert row["resource_count"] == 0 and row["client"] is None
    assert row["client_name"] == "No client yet"


def test_view_parts_come_from_discovery_and_fleet():
    views = declarations()
    host = views["agents.Host"]
    assert host.workspace is not None and host.workspace.model == "discovery.Resource"
    assert [a.key for a in host.actions] == ["found"]
    assert [a.key for a in views["tenancy.Project"].actions] == [
        "project.adopt",
    ]
    env = views["tenancy.Environment"]
    assert [tab.key for tab in env.form.children if isinstance(tab, Tab)][-2:] == [
        "operations",
        "settings",
    ]


def test_attention_count_comes_from_the_sources_of_every_module(world):
    """`base` adds up what the modules declare in `shell.py`; `test_attention_counts_once.py`."""
    rows = api_as(make_admin()).get("/api/v1/models/tenancy.client/").json()["results"]
    assert rows and all(isinstance(row["attention_count"], int) for row in rows)


def test_operation_audit_includes_discovery_scans():
    from fleet.operations.models import Operation

    assert "discovery.scan" in {t for t, _ in Operation().audit_targets()}


@pytest.mark.parametrize(
    ("action", "detail", "kept"),
    [
        (
            "discovery.scan_failed",
            {"scan_id": 1, "reason": "x", "secret": "s"},
            {"scan_id", "reason"},
        ),
        ("discovery.resource_accepted", {"kind": "k", "token": "t"}, {"kind"}),
        ("host.created", {"name": "h", "key": "k"}, {"name"}),
        ("agent.enrolled", {"host_id": "1", "private": "p"}, {"host_id"}),
        ("operation.created", {"action_type": "a", "x": 1}, {"action_type"}),
        ("workflow.signal_rejected", {"reason": "r", "x": 1}, {"reason"}),
        ("retention.rescans_pruned", {"days": 1, "x": 1}, {"days"}),
        ("grant.created", {"role": "r", "x": 1}, {"role"}),
        ("discovery.never_registered", {"scan_id": 1}, set()),
    ],
)
def test_audit_allowlist_keeps_registered_keys_and_refuses_unregistered(action, detail, kept):
    assert set(_redact(action, detail)) == kept


def test_a_lone_server_is_shown_with_its_scan_state():
    host = make_host("hook-lone")
    body = api_as(make_admin()).get(f"/api/v1/models/agents.host/{host.pk}").json()
    assert body["scanned"] is False
