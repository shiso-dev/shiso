"""The tab Plan of every action is one list, What, File, Before and After, made from the stored
plan in usual words. No JSON."""

import json
from typing import Any

import pytest

from base.tests.invitations_grants_helpers import api_as
from fleet.operations import actions
from fleet.operations.models import Operation
from server_config import services as server_config

from .deploy_check_helpers import MARK
from .shared_plan_helpers import Shared, read, restate

pytestmark = pytest.mark.django_db
COLUMNS = ["what", "file", "before", "after"]
RAW = ("agent_task", "step-1", "core.", "noop.", "host_id", "{")


def _service(verb: str) -> dict[str, Any]:
    return {
        "effect": "agent_task", "step_id": "step-1", "task_type": f"core.service.{verb}",
        "args": {"unit": "odoo18.service"}, "resource": "service:7.odoo18.service", "host_id": 7,
    }  # fmt: skip


SAMPLES: dict[str, dict[str, Any]] = {
    **{f"core.service.{v}": _service(v) for v in ("restart", "start", "stop")},
    "host.discover": {"effect": "discover", "host": 7},
    "deploy.deployment.check": {
        "effect": "agent_task", "step_id": "step-1", "task_type": "core.deploy.check",
        "args": {"unit": "shiso-job-deploy-e7.service"}, "resource": "environment:7", "host_id": 7,
    },
    "noop.echo": {"effect": "echo", "message": "hello"},
    "agent.noop_marker": {
        "effect": "agent_task", "step_id": "step-1", "task_type": "noop.marker",
        "args": {"name": "marker-a"}, "resource": "host:7", "host_id": 7,
    },
    "backup.backup.take": {
        "effect": "agent_task", "step_id": "step-1", "task_type": "core.backup.start",
        "args": {"database": "acme_prod"}, "resource": "service:7.odoo18.service", "host_id": 7,
        "database": 1, "database_name": "acme_prod",
        "watch": {"task_type": "core.backup.status", "longest_seconds": 60, "gap_seconds": 5},
    },
    "backup.backup.send": {
        "effect": "agent_task", "step_id": "step-1", "task_type": "core.transfer.send",
        "args": {"unit": "shiso-job-transfer-e1.service"}, "resource": "jobs:7", "host_id": 7,
        "watch": {"task_type": "core.transfer.status", "longest_seconds": 60, "gap_seconds": 5},
    },
    "backup.destination.test": {
        "effect": "agent_task", "step_id": "step-1", "task_type": "core.transfer.test",
        "args": {"unit": "shiso-job-transfer-e1.service"}, "resource": "jobs:7", "host_id": 7,
        "watch": {"task_type": "core.transfer.status", "longest_seconds": 60, "gap_seconds": 15},
    },
    **{
        f"core.setup.{step}": {
            "effect": "agent_task", "step_id": "step-1", "task_type": f"core.setup.{step}",
            "args": {"environment": 1}, "resource": "service:7.odoo18.service", "host_id": 7,
            "about": {"environment": 1, "part": "backup", "databases": ["acme_prod"]},
            "order": {"action": "allow", "unit": "odoo18.service", "control": False, "logs": False},
        }
        for step in ("look", "apply")
    },
    "source.repository.verify": {"effect": "verify", "repository": 1},
    "source.repository.fetch": {"effect": "fetch", "repository": 1},
}  # fmt: skip


@pytest.fixture
def world(monkeypatch) -> Shared:
    world = Shared(monkeypatch)
    world.action()
    world.box = [{"effect": "something_new", "settings": {"a": [1, 2]}}]
    return world


def rows(world: Shared, operation: Operation) -> list[dict[str, Any]]:
    data = read(world.boss, operation)
    found: list[dict[str, Any]] = data.get("plan_rows")
    assert found, "the operation gives no rows of its plan"
    for row in found:
        assert sorted(row) == sorted(COLUMNS)
        for cell in row.values():
            if isinstance(cell, list):
                assert all(sorted(part) == ["change", "text"] for part in cell)
                assert {part["change"] for part in cell} <= {"unchanged", "added", "dropped"}
            else:
                assert isinstance(cell, str)
    text = json.dumps([list(row.values()) for row in found])
    assert not [word for word in RAW[:-1] if word in text]
    assert "{" not in json.dumps([c for r in found for c in r.values() if isinstance(c, str)])
    return found


def stored_as(world: Shared, key: str, effect: dict[str, Any]) -> Operation:
    # the title of a repository operation reads this argument
    repository = {"repository": 1} if key.startswith("source.") else {}
    operation = world.create(world.stg, None, **repository)
    restate(operation, [effect])
    Operation.objects.filter(pk=operation.pk).update(action_type=key)
    return operation


def test_every_action_of_the_registry_has_a_sample():
    assert {k for k in actions.ACTIONS if not k.startswith("test.")} <= set(SAMPLES)


@pytest.mark.parametrize("key", SAMPLES)
def test_every_action_type_shows_its_plan_as_rows(world, key):
    if key not in actions.ACTIONS:
        pytest.skip("not installed")
    rows(world, stored_as(world, key, SAMPLES[key]))


@pytest.mark.parametrize("verb", ["restart", "start", "stop"])
def test_a_service_plan_says_in_words_what_happens(world, verb):
    found = rows(world, stored_as(world, f"core.service.{verb}", _service(verb)))
    assert len(found) == 1
    text = json.dumps(found)
    assert verb in text.lower() and "odoo18.service" in text


def test_an_effect_that_no_action_describes_is_still_a_row(world):
    found = rows(world, world.create(world.stg))
    assert found[0]["what"] and "something_new" not in found[0]["what"]


def test_a_deploys_effects_show_each_file_with_before_and_after(world):
    kept = {
        "environment": world.stg.pk, "release": "20261220-1",
        "wanted": {"release": "20261224-2", "addons_path": ["/opt/new", "/opt/keep"]},
        "addons_path": ["/opt/keep", "/opt/old"], "conf": "/opt/acme/odoo.conf",
        "odoo_conf_fingerprint": MARK, "shared": [], "unassigned": False,
    }  # fmt: skip
    world.box = server_config.plan_effects(kept)
    operation = world.create(world.stg)
    link, addons = rows(world, operation)
    assert link["file"] == f"/opt/shiso/envs/{world.stg.pk}/current"
    assert (link["before"], link["after"]) == ("20261220-1", "20261224-2")
    assert link["what"] and link["what"] != "release_link"
    assert addons["file"] == "/opt/acme/odoo.conf"
    assert addons["what"] and addons["what"] != "addons_path"
    parts = {p["text"]: p["change"] for cell in (addons["before"], addons["after"]) for p in cell}
    assert parts == {"/opt/keep": "unchanged", "/opt/new": "added", "/opt/old": "dropped"}
    assert MARK not in json.dumps(read(world.boss, operation))


def test_an_action_gives_its_own_rows_for_the_person_who_reads(world):
    def own(effects: Any, viewer: Any) -> list[dict[str, Any]]:
        said = f"{effects[0]['effect']} read by {viewer.username}"
        return [{"what": said, "file": "", "before": "", "after": "done"}]

    world.action(rows=own)
    person = world.person("rita", "developer", world.a)
    operation = world.create(world.stg, person)
    for user in (person, world.boss):
        found = read(user, operation).get("plan_rows")
        assert found == own(operation.plan_revisions.get().content["effects"], user)


def test_the_rows_show_the_stored_version_and_no_other(world):
    world.box = [{"effect": "echo", "message": "first"}]
    operation = world.create(world.stg)
    world.box = [{"effect": "echo", "message": "what the server says today"}]
    before = json.dumps(rows(world, operation))
    assert "first" in before and "today" not in before
    restate(operation, [{"effect": "echo", "message": "second"}])
    assert "second" in json.dumps(rows(world, operation))


def _nodes(tree: Any) -> Any:
    if isinstance(tree, dict):
        yield tree
    for child in (
        tree.values() if isinstance(tree, dict) else tree if isinstance(tree, list) else []
    ):
        yield from _nodes(child)


def test_the_tab_plan_is_that_list_and_nothing_else(world):
    form = api_as(world.boss).get("/api/v1/views/operations.Operation").json()["form"]
    pages = [n for n in _nodes(form) if n.get("label") == "Plan" and n.get("children")]
    assert len(pages) == 1
    shown = [n for n in _nodes(pages[0]) if n.get("type") == "field" and not n.get("hidden")]
    assert [n["field"] for n in shown] == ["plan_rows"]
    assert shown[0]["widget"] == "line_table"
    assert shown[0].get("help"), "the professional words are explained behind the help icon"
    assert [(c["name"], c["label"]) for c in shown[0]["columns"]] == [
        (name, name.capitalize()) for name in COLUMNS
    ]
