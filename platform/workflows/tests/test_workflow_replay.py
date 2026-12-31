"""P15: the determinism guard for workflow modules, and replay of saved real histories.

Neither needs PostgreSQL or Temporal. Histories under `workflows/histories/` were recorded from
real runs (`SHISO_RECORD_HISTORIES=1 pytest -m integration platform/fleet/tests/test_workflow.py`;
those of the scheduled workflows before the runner moved to `base`, `prune_open` in the middle);
re-record them only on purpose, after deciding how already-running workflows will be handled
(patching or a new workflow type, see docs/evidence/P15.md).
"""

import ast
import asyncio
import inspect
import re
from datetime import timedelta
from pathlib import Path

import pytest
from temporalio import workflow
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer, UnsandboxedWorkflowRunner

import workflows
from base.runner.worker import WORKFLOWS

WORKFLOWS_DIR = Path(workflows.__file__).parent
HISTORIES = sorted((WORKFLOWS_DIR / "histories").glob("*.json"))

# A name matches itself and anything below it ("time" bans time.sleep, "os.environ" os.environ.get).
BANNED = frozenset(
    {
        "datetime.datetime.now",
        "datetime.datetime.utcnow",
        "datetime.date.today",
        "time",
        "random",
        "uuid.uuid4",
        "django",
        "os.environ",
        "os.getenv",
        "socket",
        "requests",
        "httpx",
        "urllib",
        "psycopg",
        "threading",
        "asyncio.sleep",  # use workflow.sleep
    }
)


def _dotted(node: ast.expr) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else None


def violations(source: str) -> list[str]:
    """Banned imports and uses in `source`, resolving import aliases ("line N: dotted.name")."""
    tree = ast.parse(source)
    origin: dict[str, str] = {}  # local name -> what it was imported as
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                origin[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                origin[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    found: list[str] = []
    for node in ast.walk(tree):
        candidates: list[str] = []
        if isinstance(node, ast.Import):
            candidates = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            candidates = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        elif isinstance(node, ast.Name | ast.Attribute) and (dotted := _dotted(node)):
            head, _, rest = dotted.partition(".")
            if head in origin:
                candidates = [origin[head] + ("." + rest if rest else "")]
        for name in candidates:
            if any(name == b or name.startswith(b + ".") for b in BANNED):
                found.append(f"line {getattr(node, 'lineno', 0)}: {name}")
    return sorted(set(found))


def workflow_modules() -> set[Path]:
    """The file of every workflow a loaded module lists, wherever it stands."""
    return {Path(inspect.getfile(w)) for w in WORKFLOWS}


def test_the_guard_finds_the_workflow_module_and_it_is_clean():
    modules = workflow_modules()
    assert WORKFLOWS_DIR / "operation.py" in modules
    assert WORKFLOWS_DIR.parent / "base" / "runner" / "prune.py" in modules
    assert WORKFLOWS_DIR / "activities.py" not in modules  # activities may use Django
    for module in modules:
        assert violations(module.read_text()) == [], module.name


def test_no_workflow_of_shiso_is_missing_from_the_lists():
    """A workflow no `jobs.py` lists would be served by no worker and checked by nothing."""
    defined = {
        p
        for p in WORKFLOWS_DIR.parent.glob("*/**/*.py")
        if "tests" not in p.parts and re.search(r"^@workflow\.defn", p.read_text("utf-8"), re.M)
    }
    assert defined == workflow_modules()


@pytest.mark.parametrize(
    "source",
    [
        "import datetime\nx = datetime.datetime.now()",
        "from datetime import datetime\nx = datetime.now()",
        "from datetime import datetime as dt\nx = dt.utcnow()",
        "from datetime import date\nx = date.today()",
        "import time\ntime.sleep(1)",
        "from time import monotonic",
        "import random\nrandom.random()",
        "import uuid\nuuid.uuid4()",
        "import os\nx = os.environ['A']",
        "import os\nx = os.getenv('A')",
        "from os import environ",
        "import asyncio\nawait asyncio.sleep(1)",
        "from django.db import models",
        "import socket",
        "import requests",
        "import httpx",
        "import urllib.request",
        "import psycopg",
        "import threading",
    ],
)
def test_the_guard_catches_each_forbidden_construct(source):
    assert violations(source) != []


def test_the_guard_allows_what_workflows_may_use():
    ok = "import asyncio\nfrom datetime import timedelta\nfrom temporalio import workflow\n"
    ok += "t = workflow.now()\nawait workflow.sleep(1)\nawait asyncio.gather()\n"
    assert violations(ok) == []


# --- replay ---------------------------------------------------------------------------------


async def replay(history_json: str, *workflow_classes: type, sandboxed: bool = True) -> None:
    kwargs = {} if sandboxed else {"workflow_runner": UnsandboxedWorkflowRunner()}
    await Replayer(workflows=list(workflow_classes), **kwargs).replay_workflow(  # type: ignore[arg-type]
        WorkflowHistory.from_json("saved-history", history_json)
    )


@pytest.mark.replay
def test_there_are_saved_histories_to_replay():
    assert {p.stem for p in HISTORIES} >= {
        "happy_path",
        "rejected_then_approved",
        "agent_noop_marker",
        "host_discover",
        "service_steps",
        "service_single",
        "long_job",
        "long_job_canceled",
        "long_job_in_turn",
        "prune",
        "prune_open",
        "rescan",
        "lease_sweep",
    }


@pytest.mark.replay
@pytest.mark.parametrize("path", HISTORIES, ids=lambda p: p.stem)
def test_saved_history_replays_against_the_current_workflow(path):
    asyncio.run(replay(path.read_text(), *WORKFLOWS))


@workflow.defn(name="OperationWorkflow")
class ReorderedWorkflow:
    """The current workflow with one extra activity before the first one: not replay-compatible."""

    @workflow.signal
    def approve(self, message: object) -> None:
        pass

    @workflow.run
    async def run(self, operation_id: str) -> str:
        await workflow.execute_activity("audit_extra", start_to_close_timeout=timedelta(seconds=5))
        await workflow.wait_condition(lambda: False)
        return "never"


@pytest.mark.replay
def test_replay_fails_when_the_workflow_code_is_not_deterministic():
    history = (WORKFLOWS_DIR / "histories" / "happy_path.json").read_text()
    with pytest.raises(workflow.NondeterminismError):
        asyncio.run(replay(history, ReorderedWorkflow, sandboxed=False))
