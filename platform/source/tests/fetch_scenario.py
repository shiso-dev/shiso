"""The workflow of "Fetch now" on a real Temporal, with activities that write down their names."""

import contextlib
from typing import Any
from uuid import uuid4

from django.conf import settings
from temporalio import activity
from temporalio.client import Client
from temporalio.exceptions import ApplicationError
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from base.runner.queues import BACKGROUND_QUEUE
from source.job_workflows import SourceFetchWorkflow


async def scenario(
    claims: list[dict[str, int]], state: str | None, background: bool = True
) -> list[tuple[Any, ...]]:
    done: list[tuple[Any, ...]] = []

    @activity.defn(name="source_fetch_claim")
    async def claim(operation: str) -> dict[str, int]:
        done.append(("claim",))
        return claims.pop(0)

    @activity.defn(name="source_look")
    async def look(repository: int) -> str:
        if state is None:
            raise ApplicationError("gone")
        return state

    @activity.defn(name="source_let_go")
    async def let_go(repository: int) -> None:
        done.append(("let_go", repository))

    @activity.defn(name="source_fetched")
    async def fetched(operation: str, found: str) -> dict[str, str]:
        assert found == state
        return {"outcome": "succeeded", "reason": ""}

    @activity.defn(name="finish")
    async def finish(operation: str, outcome: str, reason: str) -> None:
        done.append(("finish", outcome, reason))

    client = await Client.connect(settings.TEMPORAL_ADDRESS, namespace=settings.TEMPORAL_NAMESPACE)
    queue = f"source-fetch-{uuid4().hex}"
    # Unsandboxed, so that a test can shorten a time of the workflow.
    person = Worker(
        client, task_queue=queue, workflows=[SourceFetchWorkflow],
        activities=[claim, let_go, fetched, finish], workflow_runner=UnsandboxedWorkflowRunner(),
    )  # fmt: skip
    looks = Worker(client, task_queue=BACKGROUND_QUEUE, activities=[look])
    async with person, looks if background else contextlib.nullcontext():
        await client.execute_workflow(
            SourceFetchWorkflow.run, "operation", id=queue, task_queue=queue
        )
    return done
