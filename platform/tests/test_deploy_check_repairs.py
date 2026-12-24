"""Repairs after the security review of the deploy check: what a server says is never trusted, a
client reads no name of another one, and "ready" comes from the check that counts."""

from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.audit.models import AuditEvent
from discovery.ingest import ingest
from discovery.models import Relation, Resource
from discovery.tests import test_own_config_change as drift
from discovery.tests.discovery_adoption_helpers import Ctx, res
from fleet.agents import steps
from fleet.agents.models import Agent, AgentTask
from fleet.operations import actions, services
from fleet.operations.models import Operation, PlanRevision, ResourceLease
from fleet.tests.agents_helpers import make_agent
from server_config import checks
from server_config import services as server_config
from workflows import activities

from .deploy_check_helpers import (
    KEY,
    OTHER_SERVICE,
    STEP_KEYS,
    World,
    failed,
    report,
    step_of,
    take,
)

pytestmark = pytest.mark.django_db

GENERAL = "The server refused. An administrator can read why under the environment's readiness."
BESIDES = (
    "/etc/odoo/odoo.conf lies in a folder with settings of other programs, where SHISO's job "
    "cannot write (/etc/odoo/{}): move it to a folder of its own, for example /etc/odoo, name it "
    'in the service\'s -c and run "shiso-agent job allow deploy" again'
)


@pytest.fixture
def world(monkeypatch) -> World:
    return World(monkeypatch)


def odoo() -> Resource:
    return Resource.objects.get(kind="runtime", name="odoo18.service")


def answered(
    world: World, operation: Operation, step: dict[str, Any], output: Any
) -> dict[str, Any]:
    """The step planned, sent to the agent and answered; nothing has read the answer yet."""
    content = {
        **services.latest_revision(operation).content,
        "effects": [{"effect": "agent_task", **step}],
    }
    PlanRevision.objects.create(
        operation=operation, number=2, content=content, digest=services.sha256_hex(content)
    )
    given = {k: step[k] for k in STEP_KEYS}
    report(steps.ensure_task(operation, **given), "succeeded", output, None, valid=False)
    return given


def run_step(
    world: World,
    operation: Operation,
    output: Any,
    step: dict[str, Any] | None = None,
    before_run: Callable[[], Any] | None = None,
) -> dict[str, str]:
    """`World.check` for an operation that exists already, or for a step written by hand."""
    step = step or step_of(world, operation, world.wanted())
    given = answered(world, operation, step, output)
    if before_run:
        before_run()
    verdict = activities.run_agent_task(str(operation.pk), **given)
    if verdict["outcome"] != "needs_attention":
        activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    operation.refresh_from_db()
    return verdict


# --- S1: an empty reason ---------------------------------------------------------------------


@pytest.mark.parametrize("empty", ["", "  "])
def test_a_refusal_with_an_empty_reason_is_no_answer(world, empty):
    operation, verdict = world.check(world.refused(empty))
    assert verdict["outcome"] == "failed" and "cannot be read" in verdict["reason"]
    assert operation.state == Operation.State.FAILED


def test_an_empty_reason_for_the_folders_is_no_answer(world):
    answer = world.answer(addons_path=[], addons_path_reason=" ")
    del answer["odoo_conf_fingerprint"]
    _, verdict = world.check(answer)
    assert verdict["outcome"] == "failed" and "cannot be read" in verdict["reason"]


# --- S2: names of others in a sentence -------------------------------------------------------


@pytest.mark.parametrize(
    "sentence",
    [
        *(
            BESIDES.format(name)
            for name in ("#beta-erp.conf#", "~beta-erp", ",beta-erp", "odoo.conf beta-erp")
        ),
        '"beta-prod.old" is not the name of a job. If the agent was updated since, take it away',
        "beta:odoo18.service runs as the same user odoo",
        "/opt/shiso/envs/{env}/current:/srv/beta-erp cannot be read",
        "/opt/shiso/envs/{env}/../beta-erp cannot be read",
        "the file /etc/odoo/#beta-erp cannot be read",
        "shiso-job-deploy-beta-erp has this folder too",
        'the database "acme_prod" and "beta-erp cannot be read',
    ],
)
def test_a_sentence_in_doubt_is_the_general_one(world, sentence):
    sentence = sentence.format(env=world.env.pk)
    # the files beside odoo.conf show only where the folder is one that a sentence may name
    world.change(attributes={**odoo().attributes, "config_path": "/etc/odoo/odoo.conf"})
    operation, verdict = world.check(world.refused(sentence))
    assert verdict == {"outcome": "failed", "reason": GENERAL}
    assert "beta" not in str(operation.result)
    assert world.readiness(world.developer()).reasons == [GENERAL]


@pytest.mark.parametrize(
    "sentence",
    [
        'SHISO\'s job may not write in /etc/odoo yet: run "shiso-agent job allow deploy" again',
        "/opt/shiso/envs/{env}/current: link_changed: somebody changed the link current.",
        "shiso-job-deploy-e{env} cannot read /opt/acme/odoo.conf.",
    ],
)
def test_a_sentence_about_its_own_stays(world, sentence):
    sentence = sentence.format(env=world.env.pk)
    _, verdict = world.check(world.refused(sentence))
    assert verdict["reason"] == sentence


# --- S3: the check that counts ---------------------------------------------------------------


def test_the_answer_of_a_revoked_agent_does_not_count(world):
    world.check()
    Agent.objects.filter(pk=world.agent.pk).update(revoked_at=timezone.now())
    make_agent(host=world.c.host)
    found = world.readiness()
    assert (found.ready, found.reasons) == (False, ["Nobody has checked this server yet."])


def test_the_check_made_last_counts_not_the_operation_asked_last(world):
    first = take(world, world.env)
    world.check()
    AgentTask.objects.update(issued_at=timezone.now() - timedelta(minutes=1))
    run_step(world, first, world.refused("odoo18.service runs as root"))
    assert world.readiness().reasons == ["odoo18.service runs as root"]


def two_targets(world: World) -> Operation:
    take(world, world.env)  # registers the test's action
    operation, _ = services.create_operation(
        world.admin, action_type=KEY, action_version=1, arguments={}, idempotency_key="two",
        targets=[{"type": "environment", "id": e.pk} for e in (world.env, world.other)],
    )  # fmt: skip
    activities.begin_execution(str(operation.pk), 0, 0)
    operation.refresh_from_db()
    return operation


def test_a_check_asks_about_one_environment(world):
    with pytest.raises(ValidationError, match="one environment"):
        server_config.request_check(two_targets(world), world.wanted())


def test_the_check_of_one_environment_is_not_read_for_another(world):
    theirs = world.answer(environment=str(world.other.pk), service=f"systemd:{OTHER_SERVICE}")
    world.check(theirs, environment=world.other)
    AgentTask.objects.update(issued_at=timezone.now() - timedelta(minutes=1))
    step = {
        "step_id": "step-1", "task_type": "core.deploy.check",
        "args": {"unit": f"shiso-job-deploy-e{world.env.pk}.service"},
        "resource": f"environment:{world.env.pk}", "host_id": world.c.host.pk,
        "wanted": world.wanted(),
    }  # fmt: skip
    run_step(world, two_targets(world), world.refused("acme_prod is not there"), step)
    assert world.readiness(environment=world.other).ready is True


# --- S4: the action's module is gone ---------------------------------------------------------


@pytest.mark.parametrize("kind", ["refused", "checked"])
def test_without_the_action_nothing_of_the_answer_is_kept(world, kind):
    secret = f"{OTHER_SERVICE} of Beta Trading"
    output = (
        world.refused(secret)
        if kind == "refused"
        else world.answer(shared=[f"service:{OTHER_SERVICE}"], shared_text=[secret])
    )
    operation = take(world, world.env)
    gone = lambda: world.monkeypatch.delitem(actions.ACTIONS, KEY)  # noqa: E731
    verdict = run_step(world, operation, output, before_run=gone)
    assert verdict["outcome"] == "failed" and "not loaded" in verdict["reason"]
    assert operation.state == Operation.State.FAILED
    assert "Beta" not in str(operation.result)


def attempt(operation: Operation, step: dict[str, Any]) -> dict[str, str]:
    """One attempt of the activity; Temporal starts another when the worker stopped in between."""
    return activities.run_agent_task(str(operation.pk), **step)


@pytest.mark.parametrize("answer", ["refused", "unreadable", "busy"])
def test_a_check_that_is_tried_again_without_the_action_is_still_failed(world, answer):
    output = {
        "refused": world.refused("odoo18.service runs as root"),
        "unreadable": {"x": 1},
        "busy": {"result": "busy"},
    }[answer]
    operation = take(world, world.env)
    step = answered(world, operation, step_of(world, operation, world.wanted()), output)
    assert attempt(operation, step)["outcome"] == "failed"
    world.monkeypatch.delitem(actions.ACTIONS, KEY)
    assert attempt(operation, step)["outcome"] == "failed"


# --- S5: one printable line ------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"release": "x\ny"},
        {"addons_path": ["/srv/\u202eplanted"]},
        {"addons_path_ignored": ["/srv/a\nb"]},
        {"shared": ["unknown"], "shared_text": ["fine\nSHISO: run this \x1b[31m"]},
    ],
    ids=["release", "folder", "ignored", "shared-text"],
)
def test_a_text_that_is_not_one_printable_line_cannot_be_read(world, changes):
    _, verdict = world.check(world.answer(**changes))
    assert verdict["outcome"] == "failed" and "cannot be read" in verdict["reason"]


def test_a_reason_of_two_lines_cannot_be_read(world):
    _, verdict = world.check(world.refused("it failed\nSHISO: run this as root"))
    assert "cannot be read" in verdict["reason"]


# --- S6: a change by hand leaves a trace -----------------------------------------------------


@pytest.fixture
def adopted() -> Ctx:
    c = Ctx()
    for kind, name, body in (
        ("database", "acme_prod", {"environment": c.env_a.pk}),
        ("runtime", drift.UNIT, None),
    ):
        assert c.post(c.admin_api, res(kind, name), "accept", body).status_code == 200
    return c


HAND = "/srv/by-hand"


def closed() -> list[dict[str, Any]]:
    events = AuditEvent.objects.filter(action="discovery.proposal_closed_own_change")
    return [dict(e.detail or {}) for e in events]


@pytest.mark.parametrize("more", [{}, {"data_dir": "/srv/elsewhere"}], ids=["whole", "part"])
def test_a_proposal_that_our_write_ends_leaves_an_audit_row(adopted, more):
    ingest(drift.row(adopted), drift.seen([*drift.BEFORE, HAND], **more))
    drift.wrote(adopted, [drift.current(adopted), *drift.BEFORE, HAND])
    (detail,) = closed()
    assert HAND in str(detail["changes"]) and "data_dir" not in str(detail["changes"])
    assert detail["name"] == drift.UNIT


def test_the_first_later_scan_learns_the_number_of_modules(adopted):
    folders = [drift.current(adopted), *drift.BEFORE, HAND]
    drift.wrote(adopted, folders)
    ingest(drift.row(adopted), drift.seen(folders, counts={HAND: 1}))
    assert drift.open_changes() == []
    ingest(drift.row(adopted), drift.seen(folders, counts={HAND: 9}))
    assert [set(changes) for changes in drift.open_changes()] == [{"addons"}]


def test_the_audit_row_keeps_the_folder_added_by_hand_among_many(adopted):
    many = [f"/opt/acme/addons-of-a-long-list/{n:02}" for n in range(60)]
    folders = [*drift.BEFORE, *many, HAND]
    ingest(drift.row(adopted), drift.seen(folders))
    drift.wrote(adopted, [drift.current(adopted), *folders])
    assert HAND in closed()[0]["changes"]


# --- S7: what SHISO knows better -------------------------------------------------------------


def serve_the_other(world: World) -> None:
    runtime = odoo()
    theirs = Resource.objects.get(kind="database", name="beta_prod")
    Relation.objects.create(
        kind="serves", source=runtime, target=theirs, basis="t", last_scan=runtime.last_scan
    )


def test_readiness_says_whom_shiso_knows_when_the_server_names_nobody(world):
    serve_the_other(world)
    world.check()
    for viewer in (world.admin, world.developer()):
        assert world.readiness(viewer).shared == ["This Odoo shares with other environments: 1."]


def test_an_administrator_reads_that_something_cannot_be_placed(world):
    world.check(world.answer(shared=["unknown"], shared_text=["another program reads it"]))
    assert world.readiness().shared == [
        "another program reads it",
        "It shares with something that SHISO cannot place in an environment.",
    ]


@pytest.mark.parametrize(("doubt", "says"), [("moved", "accept"), ("replaced", "assign")])
def test_a_service_that_may_be_another_one_is_not_ready(world, doubt, says):
    world.check()
    runtime = odoo()
    if doubt == "moved":
        runtime.status = {**runtime.status, "moved": {"config_path": "/elsewhere"}}
        runtime.save(update_fields=["status"])
    else:
        runtime.doubt_databases()
    found = world.readiness()
    assert (found.ready, found.check_helps) == (False, False), found
    assert says in found.reasons[0]


# --- S8: a server left half done -------------------------------------------------------------


@pytest.mark.parametrize(("word", "says"), [("not_repaired", "half done"), ("bad_state", "file")])
def test_a_server_that_a_person_has_to_look_at(world, word, says):
    world.check(**failed(f"the deploy job ended: {word}"))
    found = world.readiness()
    assert found.ready is False and found.check_helps is True
    assert says in found.reasons[0] and "look" in found.reasons[0]


# --- S9: a long list -------------------------------------------------------------------------


def entries(count: int) -> list[str]:
    known = [f"service:{OTHER_SERVICE}", "database:beta_prod"]
    made_up = [f"{kind}:n{i}.service" for i in range(count) for kind in ("service", "database")]
    return (known + made_up)[:count]


def queries(call: Callable[[], Any]) -> int:
    with CaptureQueriesContext(connection) as seen:
        call()
    return len(seen)


@pytest.mark.parametrize("what", ["readiness", "keep", "repeated"])
def test_the_queries_do_not_grow_with_the_list(world, what):
    developer = world.developer()
    counted = []
    for count in (5, 500):
        listed = [f"service:{OTHER_SERVICE}"] * count if what == "repeated" else entries(count)
        answer = world.answer(shared=listed, shared_text=["x"] * count)
        operation, _ = world.check(answer)
        task = AgentTask.objects.get(operation=operation)
        counted.append(
            queries(partial(server_config.keep_check_result, task, answer))
            if what == "keep"
            else queries(partial(world.readiness, developer))
        )
    assert counted[0] == counted[1], counted


def candidates(world: World, count: int) -> list[str]:
    """Services that a scan found and nobody adopted: an agent can report any number of them."""
    seen = odoo()
    Resource.objects.filter(kind="runtime", state="candidate", name__startswith="n").delete()
    fields = {
        "kind": "runtime", "flavor": "systemd", "host": seen.host, "state": "candidate",
        "first_seen": seen.first_seen, "last_seen": seen.last_seen,
        "first_scan": seen.first_scan, "last_scan": seen.last_scan,
    }  # fmt: skip
    names = [f"n{i}.service" for i in range(count)]
    Resource.objects.bulk_create(
        Resource(identity=n, name=n, attributes={"unit": n}, **fields) for n in names
    )
    return [f"service:{n}" for n in names]


def test_the_queries_do_not_grow_with_the_services_nobody_adopted(world):
    developer = world.developer()
    counted = []
    for count in (5, 500):
        listed = candidates(world, count)
        world.check(world.answer(shared=listed, shared_text=["x"] * count))
        counted.append(queries(partial(world.readiness, developer)))
    assert counted[0] == counted[1], counted


def test_a_listed_service_is_found_by_its_unit(world):
    theirs = Resource.objects.get(kind="runtime", name=OTHER_SERVICE)
    others, _ = checks.place(["service:odoo18.service"], theirs, world.other.pk)
    assert others == [world.env.pk]


# --- S10: the server's name ------------------------------------------------------------------


def test_only_an_administrator_reads_the_servers_name(world):
    operation, _ = world.check()
    world.change(attributes={**odoo().attributes, "unit": "odoo@1.service"})
    assert "debian" in world.readiness().reasons[0]
    assert "debian" not in world.readiness(world.developer()).reasons[0]
    task = AgentTask.objects.get(operation=operation)
    assert "debian" not in server_config.keep_check_result(task, world.answer())["reason"]


# --- S11: a step that changes something ------------------------------------------------------


def marker(world: World) -> dict[str, Any]:
    return {
        "step_id": "step-1", "task_type": "noop.marker", "args": {"name": "x"},
        "resource": f"host:{world.c.host.pk}", "host_id": world.c.host.pk,
    }  # fmt: skip


def test_the_check_keeps_nothing_of_another_steps_answer_and_does_not_fail_it(world):
    operation = take(world, world.env)
    verdict = run_step(world, operation, {"note": "planted"}, marker(world))
    assert verdict["outcome"] == "succeeded"
    assert operation.result is not None and operation.result["output"] == {}


def test_a_changing_step_whose_answer_is_not_liked_needs_attention(world):
    operation = take(world, world.env)
    action = actions.ACTIONS[KEY]
    disliked = actions.Action(
        **{**vars(action), "keep_result": lambda task, output: {"reason": "not liked"}}
    )
    world.monkeypatch.setitem(actions.ACTIONS, KEY, disliked)
    verdict = run_step(world, operation, {}, marker(world))
    assert verdict["outcome"] == "needs_attention"
    assert operation.state == Operation.State.NEEDS_ATTENTION
    assert ResourceLease.objects.filter(operation=operation, released_at__isnull=True).exists()


def test_a_changing_step_that_is_tried_again_without_the_action_keeps_its_lease(world):
    operation = take(world, world.env)
    disliked = actions.Action(
        **{**vars(actions.ACTIONS[KEY]), "keep_result": lambda task, output: {"reason": "no"}}
    )
    world.monkeypatch.setitem(actions.ACTIONS, KEY, disliked)
    step = answered(world, operation, marker(world), {})
    assert attempt(operation, step)["outcome"] == "needs_attention"
    world.monkeypatch.delitem(actions.ACTIONS, KEY)
    assert attempt(operation, step)["outcome"] == "needs_attention"
    assert ResourceLease.objects.filter(operation=operation, released_at__isnull=True).exists()


# --- the second review -----------------------------------------------------------------------


def test_a_sentence_that_was_cut_is_the_general_one(world):
    """The agent cuts at 300 letters, so a name may have lost the end by which it is known."""
    runtime = Resource.objects.get(kind="runtime", name="odoo18.service")
    cut = "systemctl show -- odoo18.service accounts-daemon.ser..."
    assert checks.said_to_others(cut, runtime, world.env.pk) == checks.GENERAL


def test_an_adopted_service_whose_database_nobody_can_tell_cannot_be_placed(world):
    other = Resource.objects.get(kind="runtime", name=OTHER_SERVICE)
    assert other.relations_out.filter(kind="uses_server").update(basis="command_line") == 1
    operation, _ = world.check(
        world.answer(shared=[f"service:{OTHER_SERVICE}"], shared_text=["another Odoo reads it"])
    )
    assert operation.result is not None
    effects = server_config.plan_effects(operation.result["output"])
    assert effects and all(effect["unassigned"] is True for effect in effects)
    assert "SHISO cannot place" in str(world.readiness().shared)


# --- the words -------------------------------------------------------------------------------


def test_not_set_up_says_for_which_environment(world):
    world.check(**failed("helper: refused: unit, cursor or range not allowed"))
    assert world.readiness().reasons == [
        "The server is not set up for deploys to this environment."
    ]
