"""Helpers moved out of test_outbox.py (MOD1 part 4b)."""

import asyncio
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.conf import settings
from django.db import connection
from temporalio.client import Client

from base.accounts import permission_keys
from base.accounts.models import Role, RoleCapability, User
from base.tenancy.models import Client as TenantClient

from .environment import PLATFORM_DIR
from .invitations_grants_helpers import make_admin

committed = pytest.mark.django_db(transaction=True)


@pytest.fixture
def admin_and_client() -> tuple[User, TenantClient]:
    # A transactional test's flush wipes the roles the migrations seeded; put back what is needed.
    role, _ = Role.objects.get_or_create(key="administrator", defaults={"name": "Administrator"})
    RoleCapability.objects.get_or_create(
        role=role,
        capability=permission_keys.APPROVE_PROD_CHANGE,
        defaults={"level": "all"},
    )
    return make_admin(f"admin-{uuid.uuid4().hex[:8]}"), TenantClient.objects.create(
        name=f"C-{uuid.uuid4().hex[:8]}", slug=f"c-{uuid.uuid4().hex[:8]}"
    )


_loop = asyncio.new_event_loop()


_client: Client | None = None


def run_async(coro: Any) -> Any:
    return _loop.run_until_complete(coro)


def temporal() -> Client:
    global _client
    if _client is None:
        _client = run_async(
            Client.connect(settings.TEMPORAL_ADDRESS, namespace=settings.TEMPORAL_NAMESPACE)
        )
    return _client


def run_ids(workflow_id: str, expect: int = 1, wait: float = 15.0) -> list[str]:
    """Run IDs of every run of the workflow ID, once visibility shows at least `expect`."""

    client = temporal()  # connect before the loop is running a coroutine

    async def listing() -> list[str]:
        query = f"WorkflowId = '{workflow_id}'"
        return [w.run_id async for w in client.list_workflows(query)]

    deadline = time.monotonic() + wait
    found = run_async(listing())
    while len(found) < expect and time.monotonic() < deadline:
        time.sleep(0.3)
        found = run_async(listing())
    time.sleep(0.5)  # give a wrongly started second run time to become visible as well
    final: list[str] = run_async(listing()) if len(found) >= expect else found
    return final


@pytest.fixture
def workflow_ids() -> Iterator[list[str]]:
    """Workflow IDs a test started; terminated afterwards so the shared dev server stays tidy."""
    ids: list[str] = []
    yield ids
    for workflow_id in ids:
        try:
            run_async(temporal().get_workflow_handle(workflow_id).terminate("test cleanup"))
        except Exception:  # already closed or never started
            pass


def dispatcher_env(**overrides: str) -> dict[str, str]:
    db = connection.settings_dict  # the test database, as the role pytest uses
    return (
        dict(os.environ)
        | {
            "DJANGO_SETTINGS_MODULE": "shiso.settings",
            "SHISO_DB_NAME": db["NAME"],
            "SHISO_DB_USER": db["USER"],
            "SHISO_DB_PASSWORD": db["PASSWORD"],
            # a schedule sweeps whatever database its worker uses: only the test that is about
            # the schedule asks for it (test_a5_lease_sweep.py)
            "SHISO_LEASE_SWEEP_SCHEDULE": "0",
            "SHISO_DISCOVERY_SCHEDULE": "0",
            "SHISO_PRUNE_SCHEDULES": "0",
            "SHISO_COMMAND_SCHEDULES": "0",
        }
        | overrides
    )


def dispatch_once(**overrides: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "manage.py", "run_dispatcher", "--once"],
        cwd=PLATFORM_DIR,
        env=dispatcher_env(**overrides),
        capture_output=True,
        text=True,
        timeout=240,
    )
