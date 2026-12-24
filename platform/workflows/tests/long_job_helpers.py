"""A long job for the tests: a made-up action of a module, and the agent's words about its run."""

from collections.abc import Callable
from typing import Any

from django.utils import timezone

from fleet.agents.models import AgentTask, Host
from fleet.agents.tasks import record_result
from fleet.operations import services
from fleet.operations.actions import Action
from fleet.operations.models import Operation

KEY = "nightly.job.run"
RUN, OTHER_RUN = "a" * 32, "b" * 32
LONGEST = 22_200
WORDS = {"seq": 0}


Plan = Callable[..., list[dict[str, Any]]]


def plan_of(host: Host, units: tuple[str, ...], longest: int, gap: int) -> Plan:
    """One job for each unit, all beside the same Odoo service."""

    def plan(targets: Any, arguments: Any, viewer: Any) -> list[dict[str, Any]]:
        return [
            {
                "effect": "agent_task",
                "step_id": f"step-{number}",
                "task_type": "core.backup.start",
                "args": {"unit": unit},
                "resource": f"service:{host.pk}.odoo.service",
                "host_id": host.pk,
                "watch": {
                    "task_type": "core.backup.status",
                    "longest_seconds": longest,
                    "gap_seconds": gap,
                },
            }
            for number, unit in enumerate(units, start=1)
        ]

    return plan


def job_action(
    host: Host,
    units: tuple[str, ...] = ("one",),
    *,
    longest: int = LONGEST,
    gap: int = 300,
    **fields: Any,
) -> Action:
    names = tuple(f"shiso-job-backup-{name}.service" for name in units)
    return Action(
        **{
            "title": "Nightly job",
            "version": 1,
            "validate": lambda arguments: {},
            "plan": plan_of(host, names, longest, gap),
            "requires_approval": False,
            "runs_plan": True,
            "capability": "trigger_backup",
            "cancel_task": "core.backup.cancel",
            "refusal": "Your role does not allow the nightly job here.",
            **fields,
        }
    )


def ask_for(user: Any, environment: Any, key: str = "k") -> Operation:
    return services.create_operation(
        user, action_type=KEY, action_version=1, arguments={}, idempotency_key=key,
        targets=[{"type": "environment", "id": environment.pk}],
    )[0]  # fmt: skip


def tell(task: AgentTask, state: str, output: Any = None, error: str | None = None) -> None:
    """One word of the agent about a task, which it has fetched."""
    AgentTask.objects.filter(pk=task.pk).update(last_offered_at=timezone.now())
    WORDS["seq"] += 1
    record_result(
        task.agent, str(task.pk),
        {"task_id": str(task.pk), "state": state, "journal_seq": WORDS["seq"], "output": output,
         "error_code": error},
    )  # fmt: skip


def answer(task: AgentTask, output: Any = None, error: str | None = None) -> None:
    """The whole answer: accepted, started and the end."""
    tell(task, "accepted")
    tell(task, "started")
    tell(task, "failed" if error else "succeeded", output, error)


def started(run: str = RUN, result: str = "started", cursor: str = "s=1;i=1") -> dict[str, Any]:
    return {"result": result, "invocation_id": run, "cursor": cursor}


def state(word: str, run: str = RUN, **more: Any) -> dict[str, Any]:
    return {"state": word, "invocation_id": run, "cursor": "s=1;i=9", **more}


def done(run: str = RUN) -> dict[str, Any]:
    return state("done", run, complete=True, files=3)


def tasks(operation: Operation, kind: str) -> list[AgentTask]:
    found = AgentTask.objects.filter(operation=operation, type=f"core.backup.{kind}")
    return sorted(found, key=lambda task: (len(task.step_id), task.step_id))
