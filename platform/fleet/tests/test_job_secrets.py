"""Secrets for a job that starts on a server (agent-v1.md section 6.6): who gets them, when, and
that a value stays nowhere on the way."""

import json
import logging
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.utils import timezone
from jsonschema import Draft202012Validator

from base.audit.models import AuditEvent, ServerError
from base.tests.agents_helpers import PROTOCOL, AgentClient, error_of, signed_headers
from base.vault import services as vault
from fleet.agents.models import Agent, AgentTask
from fleet.operations import leases
from fleet.operations.actions import ACTIONS, Action
from fleet.operations.models import Operation, ResourceLease

from .agents_helpers import make_agent, make_operation, make_task

pytestmark = pytest.mark.django_db

PLANTED = "planted-7f3c0b1e-value"
NAME = "test.planted_password"
RESOURCE = "service:1.odoo-17.service"
ANSWER = Draft202012Validator(json.loads((PROTOCOL / "schemas" / "job-secrets.json").read_text()))


def _action(secrets: Callable[[Operation, AgentTask], dict[str, str]] | None) -> Action:
    return Action(
        title="Job with secrets",
        version=1,
        validate=lambda arguments: {},
        plan=lambda *args: [],
        requires_approval=False,
        secrets=secrets,
    )


def _of_the_start_only(operation: Operation, task: AgentTask) -> dict[str, str]:
    return {"password": vault.get(NAME)} if task.step_id == "start" else {}


class Job:
    """A start task that the agent has and that may ask: every condition is met."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        vault.store(None, NAME, PLANTED)
        monkeypatch.setitem(ACTIONS, "test.job", _action(_of_the_start_only))
        self.agent, self.client = make_agent()
        self.operation = self.running("test.job")
        self.task = self.start(self.operation, "start", RESOURCE)

    @staticmethod
    def running(action_type: str) -> Operation:
        operation = make_operation()
        operation.action_type, operation.state = action_type, Operation.State.RUNNING
        operation.save(update_fields=["action_type", "state"])
        return operation

    def start(self, operation: Operation, step: str, resource: str) -> AgentTask:
        generation = leases.acquire(operation, [resource], timedelta(hours=1))[resource]
        task = make_task(
            self.agent, type="core.backup.start", generation=generation, operation=operation,
            step_id=step, resource=resource, args={"unit": "shiso-job-backup-acme.service"},
        )  # fmt: skip
        assert self.client.get("/agent/v1/tasks/next").json()["task_id"] == str(task.pk)
        return task

    def ask(self, client: AgentClient | None = None, task_id: str | None = None) -> Any:
        return (client or self.client).post(path(task_id or str(self.task.pk)))

    def report(self, state: str, seq: int, output: Any = None, error: str | None = None) -> None:
        body = {
            "task_id": str(self.task.pk), "state": state, "output": output,
            "error_code": error, "journal_seq": seq,
        }  # fmt: skip
        answer = self.client.post(f"/agent/v1/tasks/{self.task.pk}/result", body)
        assert answer.status_code == 200, answer.content


def path(task_id: str) -> str:
    return f"/agent/v1/tasks/{task_id}/job-secrets"


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch) -> Job:
    return Job(monkeypatch)


def given(answer: Any) -> dict[str, str]:
    assert answer.status_code == 200, answer.content
    assert list(ANSWER.iter_errors(answer.json())) == []
    return dict(answer.json()["values"])


# --- what each refusal is about: the one thing that differs from a start that is answered --------


def another_agent(job: Job) -> Any:
    return job.ask(make_agent()[1])


def another_agent_with_a_job_of_its_own(job: Job) -> Any:
    other = Job.__new__(Job)  # somebody else's, on another server, running at the same time
    other.agent, other.client = make_agent()
    other.task = other.start(Job.running("test.job"), "start", "service:2.odoo-17.service")
    assert given(other.ask()) == {"password": PLANTED}
    return job.ask(other.client)


def a_wrong_host(job: Job) -> Any:
    Agent.objects.filter(pk=job.agent.pk).update(wrong_host=True)
    return job.ask()


def a_finished_task(job: Job) -> Any:
    job.report("accepted", 1)
    job.report("started", 2)
    job.report("succeeded", 3, {"result": "started"})
    return job.ask()


def a_failed_task(job: Job) -> Any:
    job.report("accepted", 1)
    job.report("started", 2)
    job.report("failed", 3, None, "execution_error")
    return job.ask()


def a_rejected_task(job: Job) -> Any:
    job.report("rejected", 1, None, "lock_timeout")
    return job.ask()


def a_cancelled_operation(job: Job) -> Any:
    Operation.objects.filter(pk=job.operation.pk).update(state=Operation.State.CANCELED)
    return job.ask()


def an_operation_that_does_not_run_yet(job: Job) -> Any:
    Operation.objects.filter(pk=job.operation.pk).update(state=Operation.State.QUEUED)
    return job.ask()


def a_task_that_needs_attention(job: Job) -> Any:
    AgentTask.objects.filter(pk=job.task.pk).update(
        needs_attention=True, attention_reason="no_result"
    )
    return job.ask()


def a_stale_task(job: Job) -> Any:
    leases.release(job.operation)
    leases.acquire(make_operation(), [RESOURCE], timedelta(hours=1))
    return job.ask()


def a_lease_that_ran_out(job: Job) -> Any:
    now = timezone.now()
    ResourceLease.objects.filter(operation=job.operation).update(
        acquired_at=now - timedelta(hours=2), expires_at=now - timedelta(seconds=1)
    )
    return job.ask()


def a_released_lease(job: Job) -> Any:
    leases.release(job.operation)
    return job.ask()


def an_action_without_secrets(job: Job) -> Any:
    Operation.objects.filter(pk=job.operation.pk).update(action_type="noop.echo")
    return job.ask()


def a_step_without_secrets(job: Job) -> Any:
    leases.release(job.operation)
    return job.ask(task_id=str(job.start(job.operation, "cancel", RESOURCE).pk))


def a_task_that_was_never_handed_over(job: Job) -> Any:
    AgentTask.objects.filter(pk=job.task.pk).update(last_offered_at=None)
    return job.ask()


def a_task_that_does_not_exist(job: Job) -> Any:
    return job.ask(task_id=str(uuid.uuid4()))


def a_name_that_is_no_task(job: Job) -> Any:
    return job.ask(task_id="signing_key")


REFUSALS = [
    another_agent,
    another_agent_with_a_job_of_its_own,
    a_wrong_host,
    a_finished_task,
    a_failed_task,
    a_rejected_task,
    a_cancelled_operation,
    an_operation_that_does_not_run_yet,
    a_task_that_needs_attention,
    a_stale_task,
    a_lease_that_ran_out,
    a_released_lease,
    an_action_without_secrets,
    a_step_without_secrets,
    a_task_that_was_never_handed_over,
    a_task_that_does_not_exist,
    a_name_that_is_no_task,
]


@pytest.mark.parametrize("refusal", REFUSALS, ids=lambda f: f.__name__)
def test_a_refusal_says_the_same_words_and_leaves_one_audit_row(job: Job, refusal: Any):
    assert given(job.ask()) == {"password": PLANTED}  # the same start is answered without it
    answer = refusal(job)
    assert error_of(answer, 404, "task_not_found") == {
        "code": "task_not_found",
        "message": "No secrets for this task.",
    }
    assert PLANTED not in answer.content.decode()
    row = AuditEvent.objects.get(action="agent_task.secrets_refused")
    assert row.outcome == AuditEvent.Outcome.DENIED and row.actor is None
    assert set(row.detail) == {"agent_id", "task_id", "reason"} and row.detail["reason"]
    assert "password" not in json.dumps(row.detail) and NAME not in json.dumps(row.detail)


def test_the_audit_row_names_the_agent_that_asked_and_never_repeats_its_text(job: Job):
    job.ask(task_id="signing_key")
    assert AuditEvent.objects.get(action="agent_task.secrets_refused").detail == {
        "agent_id": str(job.agent.pk),
        "task_id": "",
        "reason": "not_its_task",
    }


def test_the_agent_gets_the_values_until_it_reports_the_end_of_the_start(job: Job):
    # The agent reports in the background: it asks while SHISO knows any of these three states.
    assert given(job.ask()) == {"password": PLANTED}
    job.report("accepted", 1)
    assert given(job.ask()) == {"password": PLANTED}
    job.report("started", 2)
    answer = job.ask()
    assert given(answer) == {"password": PLANTED}
    assert answer.json()["task_id"] == str(job.task.pk)
    assert answer["Cache-Control"] == "no-store"
    rows = AuditEvent.objects.filter(action="agent_task.secrets_given")
    assert [r.detail for r in rows] == [{"agent_id": str(job.agent.pk)}] * 3
    job.report("succeeded", 3, {"result": "started"})
    error_of(job.ask(), 404, "task_not_found")


def test_a_request_cannot_be_sent_twice(job: Job):
    target = path(str(job.task.pk))
    headers: dict[str, Any] = signed_headers(job.client.key, job.client.keyid, "POST", target)
    assert job.client.api.generic("POST", target, "", "", **headers).status_code == 200
    error_of(job.client.api.generic("POST", target, "", "", **headers), 401, "replayed_nonce")


def test_a_request_cannot_name_a_secret(job: Job):
    asked = job.client.post(path(str(job.task.pk)), {"names": ["fleet.signing_key"]})
    error_of(asked, 400, "bad_request")
    error_of(job.client.post(path(str(job.task.pk)) + "?name=x"), 400, "bad_request")
    error_of(job.client.get(path(str(job.task.pk))), 405, "bad_request")


def test_the_value_stays_nowhere(job: Job, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    assert given(job.ask()) == {"password": PLANTED}
    a_finished_task(job)
    seen = {}
    with connection.cursor() as cursor:
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
        for (table,) in cursor.fetchall():
            cursor.execute(f'SELECT string_agg(t::text, chr(10)) FROM "{table}" t')
            seen[table] = cursor.fetchone()[0] or ""
    assert "agent_task.secrets_given" in seen["audit_auditevent"]  # the search reads the rows
    assert [table for table, text in seen.items() if PLANTED in text] == []
    assert PLANTED not in caplog.text


@pytest.mark.parametrize(
    "values",
    [
        {f"n{i}": PLANTED for i in range(17)},
        {"password": PLANTED + "é" * 4096},
        {"Pass word": PLANTED},
        {"password": ""},
    ],
    ids=["17 values", "over 8 KB", "a name with a space", "an empty value"],
)
def test_values_over_the_limits_are_an_error_that_shows_none(
    job: Job, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, values: Any
):
    monkeypatch.setitem(ACTIONS, "test.job", _action(lambda operation, task: values))
    answer = job.ask()
    error_of(answer, 500, "internal_error")
    assert PLANTED not in answer.content.decode() and PLANTED not in caplog.text
    assert not ServerError.objects.filter(message__contains=PLANTED).exists()
    assert not AuditEvent.objects.filter(action="agent_task.secrets_given").exists()
    assert_failure_is_audited(job)


def assert_failure_is_audited(job: Job) -> None:
    row = AuditEvent.objects.get(action="agent_task.secrets_refused")
    assert row.outcome == AuditEvent.Outcome.FAILED and row.target_id == str(job.task.pk)
    assert row.detail == {
        "agent_id": str(job.agent.pk),
        "task_id": str(job.task.pk),
        "reason": "cannot_be_read",
    }


def test_an_error_of_the_module_shows_no_value(
    job: Job, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    def quotes_it(operation: Operation, task: AgentTask) -> dict[str, str]:
        return {"port": str(int(vault.get(NAME)))}

    monkeypatch.setitem(ACTIONS, "test.job", _action(quotes_it))
    answer = job.ask()
    error_of(answer, 500, "internal_error")
    assert "test.job cannot be read: ValueError" in caplog.text
    assert PLANTED not in answer.content.decode() and PLANTED not in caplog.text
    assert not ServerError.objects.filter(message__contains=PLANTED).exists()
    assert_failure_is_audited(job)


def test_the_largest_answer_fits(job: Job, monkeypatch: pytest.MonkeyPatch):
    values = {f"n{i}": "x" * 8192 for i in range(16)}
    monkeypatch.setitem(ACTIONS, "test.job", _action(lambda operation, task: values))
    assert given(job.ask()) == values
