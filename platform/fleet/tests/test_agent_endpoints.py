"""A3: the /agent/v1/ endpoints (agent-v1.md section 6): enrol, heartbeat, tasks, results, keys."""

import hashlib
import json
import os
import uuid
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.db import IntegrityError, transaction
from django.utils import timezone
from jsonschema import Draft202012Validator

from base.audit.models import AuditEvent
from base.tests.agents_helpers import (
    MACHINE_ID,
    PROTOCOL,
    AgentClient,
    error_of,
    public_b64,
    rotation,
)
from base.tests.db_roles_helpers import _manage
from base.tests.invitations_grants_helpers import make_admin
from fleet.agents import services
from fleet.agents.models import Agent, AgentTask, AgentTaskResult, EnrollmentToken, Host
from fleet.agents.protocol import ProtocolError, canonical_json, parse_json
from fleet.operations import leases

from .agents_helpers import make_agent, make_operation, make_task

pytestmark = pytest.mark.django_db

ENVELOPE = Draft202012Validator(
    json.loads((PROTOCOL / "schemas" / "task-envelope.json").read_text())
)
TTL = timedelta(minutes=5)


# --- enrolment ---------------------------------------------------------------------------------


def enrolment(**override: Any) -> tuple[AgentClient, dict[str, Any], Host]:
    """A pending host with a token, and the enrolment request of a fresh key."""
    admin = make_admin(f"adm{uuid.uuid4().hex[:6]}")
    host = services.create_host(admin, "web-1")
    _, raw = services.issue_enrollment_token(admin, host)
    client = AgentClient("enroll")
    body = {
        "token": raw,
        "public_key": public_b64(client.key),
        "machine_id": MACHINE_ID,
        "agent_version": "0.1.0",
        "protocol": {"min": 1, "max": 1},
        **override,
    }
    return client, body, host


def test_enrolment_registers_the_key_and_marks_the_host_enrolled():
    client, body, host = enrolment()
    response = client.post("/agent/v1/enroll", body)
    assert response.status_code == 200, response.content
    reply = response.json()
    assert reply["protocol"] == {"min": 1, "max": 1} and reply["server_time_ms"] > 0
    host.refresh_from_db()
    agent = Agent.objects.get(host=host)
    assert reply["agent_id"] == str(agent.pk)
    assert (host.state, host.machine_id) == ("enrolled", MACHINE_ID) and host.enrolled_at
    assert agent.public_key == body["public_key"] and agent.last_seen is not None
    event = AuditEvent.objects.get(action="agent.enrolled")
    assert event.actor is None and event.detail == {
        "host_id": host.pk,
        "agent_id": str(agent.pk),
        "agent_version": "0.1.0",
    }
    assert body["token"] not in json.dumps(
        list(AuditEvent.objects.values_list("detail", flat=True))
    )
    # the enrolled agent can now sign as itself
    heartbeat = AgentClient(reply["agent_id"], client.key).post("/agent/v1/heartbeat", HEARTBEAT)
    assert heartbeat.status_code == 200


def test_enrolment_is_idempotent_for_the_same_token_key_and_machine():
    client, body, host = enrolment()
    first = client.post("/agent/v1/enroll", body).json()
    again = client.post("/agent/v1/enroll", body)  # a new nonce: the response was lost
    assert again.status_code == 200 and again.json()["agent_id"] == first["agent_id"]
    assert Agent.objects.filter(host=host).count() == 1
    assert AuditEvent.objects.filter(action="agent.enrolled").count() == 1


@pytest.mark.parametrize("change", ["public_key", "machine_id"])
def test_a_used_token_is_refused_for_anything_but_the_identical_repeat(change):
    client, body, _ = enrolment()
    assert client.post("/agent/v1/enroll", body).status_code == 200
    if change == "public_key":
        other = AgentClient("enroll")
        replay = other.post("/agent/v1/enroll", {**body, "public_key": public_b64(other.key)})
    else:
        replay = client.post("/agent/v1/enroll", {**body, "machine_id": "f" * 32})
    error_of(replay, 401, "invalid_enrollment_token")


def test_wrong_expired_and_revoked_tokens_look_the_same():
    client, body, host = enrolment(token="A" * 43)
    wrong = error_of(client.post("/agent/v1/enroll", body), 401, "invalid_enrollment_token")

    client, body, host = enrolment()
    EnrollmentToken.objects.filter(host=host).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    expired = error_of(client.post("/agent/v1/enroll", body), 401, "invalid_enrollment_token")

    client, body, host = enrolment()
    services.revoke_host(make_admin(f"adm{uuid.uuid4().hex[:6]}"), host)
    revoked = error_of(client.post("/agent/v1/enroll", body), 401, "invalid_enrollment_token")
    assert wrong == expired == revoked


def test_an_expired_token_also_ends_the_idempotent_repeat():
    client, body, host = enrolment()
    assert client.post("/agent/v1/enroll", body).status_code == 200
    EnrollmentToken.objects.filter(host=host).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    error_of(client.post("/agent/v1/enroll", body), 401, "invalid_enrollment_token")


def test_token_lifetime_is_thirty_minutes():
    _, _, host = enrolment()
    token = EnrollmentToken.objects.get(host=host)
    assert (
        timedelta(minutes=29, seconds=50)
        < token.expires_at - token.created_at
        <= timedelta(minutes=30)
    )


def test_a_second_token_re_enrols_a_host_and_revokes_its_old_agent():
    """The lost-key recovery of section 6.5: one active agent per host."""
    old, old_client = make_agent()
    admin = make_admin(f"adm{uuid.uuid4().hex[:6]}")
    _, raw = services.issue_enrollment_token(admin, old.host)
    fresh = AgentClient("enroll")
    body = {
        "token": raw, "public_key": public_b64(fresh.key), "machine_id": MACHINE_ID,
        "agent_version": "0.2.0", "protocol": {"min": 1, "max": 1},
    }  # fmt: skip
    assert fresh.post("/agent/v1/enroll", body).status_code == 200
    assert Agent.objects.filter(host=old.host, revoked_at__isnull=True).count() == 1
    error_of(old_client.get("/agent/v1/tasks/next"), 401, "agent_revoked")


def test_enrolling_a_key_that_is_active_elsewhere_is_refused():
    taken, taken_client = make_agent()
    client, body, _ = enrolment(public_key=public_b64(taken_client.key))
    client.key = taken_client.key  # signed by the key it enrols, as required
    error_of(client.post("/agent/v1/enroll", body), 400, "bad_request")


def test_enrolment_is_signed_by_the_key_it_enrols():
    client, body, _ = enrolment(public_key=public_b64(Ed25519PrivateKey.generate()))
    error_of(client.post("/agent/v1/enroll", body), 401, "invalid_signature")


def test_a_registered_agent_key_is_not_accepted_on_enroll_and_enroll_not_elsewhere():
    agent, client = make_agent()
    _, body, _ = enrolment()
    error_of(client.post("/agent/v1/enroll", body), 401, "unknown_key")
    error_of(AgentClient("enroll", client.key).get("/agent/v1/tasks/next"), 401, "unknown_key")


@pytest.mark.parametrize(
    "raw, status, code",
    [
        (b"{not json", 400, "invalid_json"),
        (b'{"public_key":"x","public_key":"y"}', 400, "invalid_json"),
        (b'{"public_key": 1}', 400, "schema_invalid"),
        (b"[]", 400, "schema_invalid"),
    ],
)
def test_enrolment_body_problems_are_found_before_the_token_is_looked_at(raw, status, code):
    error_of(AgentClient("enroll").post("/agent/v1/enroll", raw=raw), status, code)


def test_schema_errors_never_echo_the_token():
    client, body, _ = enrolment()
    secret = "short-secret-token"
    error = error_of(
        client.post("/agent/v1/enroll", {**body, "token": secret}), 400, "schema_invalid"
    )
    assert secret not in json.dumps(error)
    error_of(client.post("/agent/v1/enroll", {**body, "extra": 1}), 400, "schema_invalid")


def test_a_protocol_range_that_is_backwards_is_refused():
    client, body, _ = enrolment(protocol={"min": 3, "max": 2})
    error_of(client.post("/agent/v1/enroll", body), 400, "schema_invalid")


# --- heartbeat -----------------------------------------------------------------------------------

HEARTBEAT = {
    "agent_version": "0.2.0", "machine_id": MACHINE_ID, "protocol": {"min": 1, "max": 1},
    "clock_skew_ms": -42,
    "unfinished": [{"task_id": str(uuid.uuid4()), "state": "started", "journal_seq": 2}],
}  # fmt: skip


def test_heartbeat_records_version_skew_and_unfinished_and_returns_server_time():
    agent, client = make_agent(last_seen=None)
    response = client.post("/agent/v1/heartbeat", HEARTBEAT)
    assert response.status_code == 200
    reply = response.json()
    assert reply["agent_id"] == str(agent.pk) and reply["protocol"] == {"min": 1, "max": 1}
    assert abs(reply["server_time_ms"] - timezone.now().timestamp() * 1000) < 5000
    agent.refresh_from_db()
    assert (agent.agent_version, agent.clock_skew_ms, agent.wrong_host) == ("0.2.0", -42, False)
    assert agent.last_seen is not None and agent.unfinished == HEARTBEAT["unfinished"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.pop("unfinished"),
        lambda b: b.update(clock_skew_ms=1.0),  # a float token, even integral, is refused
        lambda b: b.update(machine_id="NOT-HEX"),
        lambda b: b.update(extra=1),
        lambda b: b.update(protocol={"min": 2, "max": 1}),
    ],
)
def test_a_heartbeat_that_breaks_the_schema_is_400(mutate):
    _, client = make_agent()
    body = json.loads(json.dumps(HEARTBEAT))
    mutate(body)
    error_of(client.post("/agent/v1/heartbeat", body), 400, "schema_invalid")


def test_a_machine_id_mismatch_flags_the_agent_until_a_heartbeat_matches():
    agent, client = make_agent()
    task = make_task(agent)
    wrong = {**HEARTBEAT, "machine_id": "f" * 32}
    error_of(client.post("/agent/v1/heartbeat", wrong), 403, "wrong_host")
    agent.refresh_from_db()
    assert agent.wrong_host
    error_of(client.get("/agent/v1/tasks/next"), 403, "wrong_host")
    accepted = {
        "task_id": str(task.pk),
        "state": "accepted",
        "output": None,
        "error_code": None,
        "journal_seq": 1,
    }
    error_of(client.post(f"/agent/v1/tasks/{task.pk}/result", accepted), 403, "wrong_host")
    assert client.post("/agent/v1/heartbeat", HEARTBEAT).status_code == 200
    assert not Agent.objects.get(pk=agent.pk).wrong_host


# --- tasks/next ----------------------------------------------------------------------------------


def seen_a_while_ago(agent: Agent, seconds: int) -> None:
    Agent.objects.filter(pk=agent.pk).update(last_seen=timezone.now() - timedelta(seconds=seconds))


def test_no_task_is_204_with_an_empty_body():
    _, client = make_agent()
    response = client.get("/agent/v1/tasks/next")
    assert response.status_code == 204 and response.content == b""


def test_the_envelope_is_complete_valid_and_names_the_agent():
    agent, client = make_agent()
    task = make_task(agent, args={"b": 1, "a": [1, 2]})
    response = client.get("/agent/v1/tasks/next")
    assert response.status_code == 200
    envelope = response.json()
    assert list(ENVELOPE.iter_errors(envelope)) == []
    assert envelope["task_id"] == str(task.pk) and envelope["agent_id"] == str(agent.pk)
    assert envelope["operation_id"] == str(task.operation_id)
    assert (
        envelope["args_sha256"] == hashlib.sha256(canonical_json({"a": [1, 2], "b": 1})).hexdigest()
    )
    assert envelope["fencing_generation"] == 0 and envelope["type"] == "host.facts"


def test_a_task_is_never_returned_to_another_agent():
    a, a_client = make_agent()
    b, b_client = make_agent()
    for_b = make_task(b)
    assert a_client.get("/agent/v1/tasks/next").status_code == 204
    assert b_client.get("/agent/v1/tasks/next").json()["task_id"] == str(for_b.pk)


def test_an_offered_task_comes_back_after_30_seconds_unless_acknowledged():
    agent, client = make_agent()
    task = make_task(agent)
    assert client.get("/agent/v1/tasks/next").status_code == 200
    assert client.get("/agent/v1/tasks/next").status_code == 204  # the immediate re-poll
    AgentTask.objects.filter(pk=task.pk).update(
        last_offered_at=timezone.now() - timedelta(seconds=31)
    )
    assert client.get("/agent/v1/tasks/next").json()["task_id"] == str(task.pk)
    AgentTask.objects.filter(pk=task.pk).update(
        last_offered_at=timezone.now() - timedelta(seconds=31), state="accepted"
    )
    assert client.get("/agent/v1/tasks/next").status_code == 204


def test_oldest_first_and_expired_tasks_are_skipped():
    agent, client = make_agent()
    expired = make_task(agent, ttl=timedelta(seconds=1))
    AgentTask.objects.filter(pk=expired.pk).update(
        issued_at=timezone.now() - timedelta(hours=1),
        expires_at=timezone.now() - timedelta(minutes=59),
    )
    first, second = make_task(agent), make_task(agent)
    AgentTask.objects.filter(pk=first.pk).update(issued_at=timezone.now() - timedelta(seconds=30))
    order = [client.get("/agent/v1/tasks/next").json()["task_id"] for _ in range(2)]
    assert order == [str(first.pk), str(second.pk)]
    assert client.get("/agent/v1/tasks/next").status_code == 204


@pytest.mark.parametrize("seconds_ago", [None, 600])
def test_a_stale_or_never_seen_agent_is_offered_nothing_until_it_is_live_again(seconds_ago):
    agent, client = make_agent(last_seen=None)
    task = make_task(agent)
    if seconds_ago:
        seen_a_while_ago(agent, seconds_ago)
    assert client.get("/agent/v1/tasks/next").status_code == 204  # the request itself refreshes it
    assert client.get("/agent/v1/tasks/next").json()["task_id"] == str(task.pk)


def test_a_revoked_agent_gets_no_task_and_none_can_be_issued_to_it():
    agent, client = make_agent()
    task = make_task(agent)
    services.revoke_host(make_admin(f"adm{uuid.uuid4().hex[:6]}"), agent.host)
    error_of(client.get("/agent/v1/tasks/next"), 401, "agent_revoked")
    agent.refresh_from_db()
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError):
        make_task(agent)
    assert AgentTask.objects.get(pk=task.pk).state == "pending"


def test_issue_task_refuses_what_the_contract_refuses():
    from django.core.exceptions import ValidationError

    agent, _ = make_agent()
    with pytest.raises(ValidationError):  # a mutation needs the lease generation
        make_task(agent, type="noop.marker", generation=0)
    with pytest.raises(ValidationError):
        make_task(agent, ttl=timedelta(hours=25))
    with pytest.raises(ValidationError):  # no floats
        make_task(agent, args={"x": 1.5})
    with pytest.raises(ValidationError):  # the schema's resource pattern
        make_task(agent, resource="not a resource")


# --- results -------------------------------------------------------------------------------------


def report(client: AgentClient, task: AgentTask, state: str, seq: int, **kw: Any) -> Any:
    body = {
        "task_id": str(task.pk), "state": state, "output": kw.get("output"),
        "error_code": kw.get("error_code"), "journal_seq": seq,
    }  # fmt: skip
    return client.post(f"/agent/v1/tasks/{task.pk}/result", body)


def lease_for(resource: str = "environment:5", *, expired: bool = False) -> tuple[Any, int]:
    operation = make_operation()
    now = timezone.now() - timedelta(hours=1) if expired else None
    return operation, leases.acquire(operation, [resource], TTL, now=now)[resource]


def test_an_observation_walks_accepted_started_succeeded_with_no_fence_check():
    agent, client = make_agent()
    task = make_task(agent)
    for seq, state in enumerate(["accepted", "started"], 1):
        response = report(client, task, state, seq)
        assert response.json() == {"status": "recorded", "fence": "not_applicable"}
    done = report(client, task, "succeeded", 3, output={"os": "debian"})
    assert done.json() == {"status": "recorded", "fence": "not_applicable"}
    task.refresh_from_db()
    assert (task.state, task.status) == ("succeeded", "succeeded")
    stored = AgentTaskResult.objects.get(task=task, state="succeeded")
    assert stored.output == {"os": "debian"} and stored.journal_seq == 3


def test_a_mutation_under_a_current_lease_succeeds():
    agent, client = make_agent()
    operation, generation = lease_for()
    task = make_task(agent, type="noop.marker", generation=generation, operation=operation)
    for seq, state in enumerate(["accepted", "started"], 1):
        assert report(client, task, state, seq).json()["fence"] == "current"
    assert (
        report(client, task, "succeeded", 3, output={"marker": "written"}).json()["fence"]
        == "current"
    )
    assert AgentTask.objects.get(pk=task.pk).status == "succeeded"


@pytest.mark.parametrize("how", ["superseded", "released", "expired"])
def test_a_stale_fence_is_stored_and_flagged_and_never_marks_success(how):
    agent, client = make_agent()
    if how == "expired":
        operation, generation = lease_for(expired=True)
    else:
        operation, generation = lease_for()
        leases.release(operation)
        if how == "superseded":
            leases.acquire(make_operation(), ["environment:5"], TTL)
    task = make_task(agent, type="noop.marker", generation=generation, operation=operation)
    report(client, task, "accepted", 1)
    report(client, task, "started", 2)
    response = report(client, task, "succeeded", 3, output={"marker": "written"})
    assert response.status_code == 200
    assert response.json() == {"status": "recorded", "fence": "stale"}
    task.refresh_from_db()
    assert task.state == "succeeded"  # exactly what the agent reported ...
    assert (
        task.status == "needs_attention" and task.attention_reason == "stale_fence"
    )  # ... not a success
    assert AgentTaskResult.objects.get(task=task, state="succeeded").output == {"marker": "written"}
    assert AuditEvent.objects.filter(action="agent_task.needs_attention").count() == 1
    assert not AgentTask.objects.filter(
        pk=task.pk, needs_attention=False, state="succeeded"
    ).exists()


def test_a_duplicate_returns_the_fence_of_the_first_acceptance():
    agent, client = make_agent()
    operation, generation = lease_for()
    task = make_task(agent, type="noop.marker", generation=generation, operation=operation)
    assert report(client, task, "accepted", 1).json() == {"status": "recorded", "fence": "current"}
    leases.release(operation)  # the lease ends later; the repeat must not change the answer
    assert report(client, task, "accepted", 1).json() == {"status": "duplicate", "fence": "current"}
    assert AgentTaskResult.objects.filter(task=task).count() == 1


def test_a_repeat_that_differs_is_a_conflict_and_changes_nothing():
    agent, client = make_agent()
    task = make_task(agent)
    report(client, task, "accepted", 1)
    report(client, task, "started", 2)
    first = report(client, task, "succeeded", 3, output={"a": 1})
    assert first.status_code == 200
    assert report(client, task, "succeeded", 3, output={"a": 1}).json()["status"] == "duplicate"
    assert (
        report(client, task, "accepted", 1).json()["status"] == "duplicate"
    )  # an old state, still identical
    error_of(report(client, task, "succeeded", 3, output={"a": 2}), 409, "result_conflict")
    error_of(report(client, task, "succeeded", 4, output={"a": 1}), 409, "result_conflict")
    assert AgentTaskResult.objects.get(task=task, state="succeeded").output == {"a": 1}


@pytest.mark.parametrize(
    "first, second, seq",
    [
        (None, "started", 1),
        (None, "succeeded", 1),
        ("accepted", "succeeded", 2),
        ("accepted", "failed", 2),
        ("rejected", "accepted", 2),
        ("accepted", "started", 1),  # journal_seq must strictly increase
    ],
)
def test_illegal_transitions_are_409(first, second, seq):
    agent, client = make_agent()
    task = make_task(agent)
    if first:
        assert (
            report(
                client, task, first, 1, error_code="stale_fence" if first == "rejected" else None
            ).status_code
            == 200
        )
    kw: dict[str, Any] = (
        {"output": {}}
        if second == "succeeded"
        else {"error_code": "execution_error"}
        if second == "failed"
        else {}
    )
    error_of(report(client, task, second, seq, **kw), 409, "invalid_transition")


def test_rejected_and_failed_carry_their_error_code():
    agent, client = make_agent()
    rejected, failed = make_task(agent), make_task(agent)
    assert report(client, rejected, "rejected", 1, error_code="args_invalid").status_code == 200
    report(client, failed, "accepted", 1)
    report(client, failed, "started", 2)
    assert report(client, failed, "failed", 3, error_code="execution_error").status_code == 200
    assert AgentTask.objects.get(pk=rejected.pk).state == "rejected"
    assert AgentTask.objects.get(pk=failed.pk).status == "failed"


def test_an_interrupted_effect_needs_attention_not_a_plain_failure():
    agent, client = make_agent()
    operation, generation = lease_for()  # a mutation: an interrupted observation is a plain failure
    task = make_task(agent, type="noop.marker", generation=generation, operation=operation)
    report(client, task, "accepted", 1)
    report(client, task, "started", 2)
    assert report(client, task, "failed", 3, error_code="interrupted").status_code == 200
    task.refresh_from_db()
    assert (task.status, task.attention_reason) == ("needs_attention", "interrupted")


def test_another_agents_unknown_and_malformed_task_ids_are_404():
    a, a_client = make_agent()
    b, _ = make_agent()
    theirs = make_task(b)
    error_of(report(a_client, theirs, "accepted", 1), 404, "task_not_found")
    ghost = uuid.uuid4()
    body = {
        "task_id": str(ghost),
        "state": "accepted",
        "output": None,
        "error_code": None,
        "journal_seq": 1,
    }
    error_of(a_client.post(f"/agent/v1/tasks/{ghost}/result", body), 404, "task_not_found")
    error_of(a_client.post("/agent/v1/tasks/not-a-uuid/result", body), 404, "task_not_found")
    assert AgentTask.objects.get(pk=theirs.pk).state == "pending"


def test_the_body_task_id_must_match_the_path():
    agent, client = make_agent()
    task, other = make_task(agent), make_task(agent)
    body = {
        "task_id": str(other.pk),
        "state": "accepted",
        "output": None,
        "error_code": None,
        "journal_seq": 1,
    }
    error_of(client.post(f"/agent/v1/tasks/{task.pk}/result", body), 400, "bad_request")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.update(state="succeeded", output=None),  # succeeded needs an object
        lambda b: b.update(state="rejected", error_code=None),
        lambda b: b.update(error_code="made_up_code", state="rejected"),
        lambda b: b.update(journal_seq=0),
        lambda b: b.update(journal_seq=1.0),
        lambda b: b.update(state="working"),
        lambda b: b.pop("output"),
    ],
)
def test_a_result_that_breaks_the_schema_is_400(mutate):
    agent, client = make_agent()
    task = make_task(agent)
    body = {
        "task_id": str(task.pk),
        "state": "accepted",
        "output": None,
        "error_code": None,
        "journal_seq": 1,
    }
    mutate(body)
    error_of(client.post(f"/agent/v1/tasks/{task.pk}/result", body), 400, "schema_invalid")
    assert not AgentTaskResult.objects.exists()


def test_the_runtime_role_cannot_rewrite_stored_results():
    proc = _manage(  # the privileges are on the real database, not the test copy
        "migrate",
        SHISO_DB_USER="shiso_migrate",
        SHISO_DB_PASSWORD=os.environ["SHISO_MIGRATE_DB_PASSWORD"],
    )
    assert proc.returncode == 0, proc.stderr
    with psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=os.environ["SHISO_DB_NAME"],
        user="shiso_app",
        password=os.environ["SHISO_DB_PASSWORD"],
        autocommit=True,
    ) as conn:
        for sql in (
            "UPDATE agents_agenttaskresult SET state = 'x' WHERE false",
            "DELETE FROM agents_agenttaskresult WHERE false",
            "TRUNCATE agents_agenttaskresult",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql)


# --- key rotation --------------------------------------------------------------------------------


def test_rotation_activates_the_new_key_and_refuses_the_old():
    agent, old = make_agent()
    new = AgentClient(str(agent.pk))
    response = old.post("/agent/v1/keys/rotate", rotation(old, new.key))
    assert response.status_code == 200 and response.json()["agent_id"] == str(agent.pk)
    error_of(old.get("/agent/v1/tasks/next"), 401, "invalid_signature")
    assert new.get("/agent/v1/tasks/next").status_code == 204
    event = AuditEvent.objects.get(action="agent.key_rotated")
    assert event.detail == {"host_id": agent.host_id, "agent_id": str(agent.pk)}
    assert public_b64(new.key) not in json.dumps(event.detail)


def test_rotation_is_signed_by_the_current_key_and_validated():
    agent, client = make_agent()
    _, other = make_agent()
    impostor = AgentClient(str(agent.pk))
    error_of(
        impostor.post("/agent/v1/keys/rotate", rotation(client, impostor.key)),
        401,
        "invalid_signature",
    )
    error_of(
        client.post("/agent/v1/keys/rotate", rotation(client, client.key)),
        400,
        "bad_request",
    )
    error_of(
        client.post("/agent/v1/keys/rotate", rotation(client, other.key)),
        400,
        "bad_request",
    )
    error_of(
        client.post(
            "/agent/v1/keys/rotate", {**rotation(client, impostor.key), "new_public_key": "short"}
        ),
        400,
        "schema_invalid",
    )
    error_of(
        client.post("/agent/v1/keys/rotate", {**rotation(client, impostor.key), "x": 1}),
        400,
        "schema_invalid",
    )


# --- database invariants -------------------------------------------------------------------------


def test_the_database_allows_one_active_agent_per_host_and_one_agent_per_token():
    agent, _ = make_agent()
    with pytest.raises(IntegrityError), transaction.atomic():
        make_agent(host=agent.host)
    Agent.objects.filter(pk=agent.pk).update(revoked_at=timezone.now())
    make_agent(host=agent.host)  # fine once the first is revoked
    token = EnrollmentToken.objects.create(
        host=agent.host, token_hash="a" * 64, created_by=agent.host.created_by
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        EnrollmentToken.objects.filter(pk=token.pk).update(
            used_at=timezone.now()
        )  # used without an agent
    other, _ = make_agent()
    EnrollmentToken.objects.filter(pk=token.pk).update(used_at=timezone.now(), agent=other)
    with pytest.raises(IntegrityError), transaction.atomic():
        EnrollmentToken.objects.create(
            host=agent.host,
            token_hash="b" * 64,
            created_by=agent.host.created_by,
            used_at=timezone.now(),
            agent=other,
        )  # a second token for the same agent


def test_task_id_is_unique_and_a_host_cannot_be_revoked_without_a_timestamp():
    agent, _ = make_agent()
    task = make_task(agent)
    with pytest.raises(IntegrityError), transaction.atomic():
        AgentTask.objects.bulk_create(
            [
                AgentTask(
                    **{f.attname: getattr(task, f.attname) for f in AgentTask._meta.concrete_fields}
                )
            ]
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        Host.objects.filter(pk=agent.host_id).update(state="revoked")


# --- canonical JSON and strict parsing (section 5) -----------------------------------------------

CANONICAL = json.loads((PROTOCOL / "vectors" / "canonical-json.json").read_text("utf-8"))


@pytest.mark.parametrize("case", CANONICAL["cases"], ids=lambda c: c["id"])
def test_canonical_json_vectors_through_the_platform_code(case):
    if case["valid"]:
        raw = canonical_json(case["value"])
        assert raw.decode() == case["canonical"]
        assert hashlib.sha256(raw).hexdigest() == case["sha256"]
    else:
        with pytest.raises((ProtocolError, ValueError)):
            canonical_json(parse_json(case["json_text"].encode()))
