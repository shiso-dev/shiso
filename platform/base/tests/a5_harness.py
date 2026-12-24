"""a5_harness: the part that needs base (MOD1 part 4b)."""

import functools
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from .environment import PLATFORM_DIR
from .outbox_helpers import admin_and_client, dispatcher_env

"""Real processes for the A5 tests: the platform (runserver), the built Go agent, a Temporal worker.

Nothing here is mocked. The platform and the worker run against the test database (as the
dispatcher tests do), the agent is the binary `go build` makes from agent/, enrolled with a real
single-use token over HTTP, and "the host" is a temporary state directory. Processes are judged by
the database, the agent's files and its log, never by exit codes.

The modules that use real processes also commit data. A transactional test flushes the roles the
migrations seeded; `conftest.py` puts them back after every such test, so the module names no
longer have to sort last (the old `test_zz_*` workaround, closed in the M04 gate).
"""


REPO = PLATFORM_DIR.parent


admin_and_client = admin_and_client  # the fixture the ones below use


def wait_until(condition: Callable[[], Any], what: str, timeout: float = 60.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = condition()
        if value:
            return value
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.25)


@functools.cache
def agent_binary() -> Path:
    """The agent, built once per test session. In CI, Go is installed by the workflow."""
    go = shutil.which("go") or "/usr/local/go/bin/go"
    if not Path(go).exists():
        if os.environ.get("CI"):
            pytest.fail("Go is required for the agent end-to-end tests")
        pytest.skip("Go is not installed")
    out = Path(tempfile.mkdtemp(prefix="shiso-agent-bin-")) / "shiso-agent"
    subprocess.run(
        [go, "build", "-trimpath", "-o", str(out), "./cmd/shiso-agent"],
        cwd=REPO / "agent",
        env={**os.environ, "CGO_ENABLED": "0"},
        check=True,
        timeout=900,
    )
    return out


class Platform:
    """`manage.py runserver` on a free local port, against the test database."""

    def __init__(self, **env: str) -> None:
        self.env = env
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen[bytes] | None = None
        self.log = tempfile.NamedTemporaryFile(
            prefix="shiso-platform-", suffix=".log", delete=False
        )

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "manage.py", "runserver", f"127.0.0.1:{self.port}", "--noreload"],
            cwd=PLATFORM_DIR,
            env=dispatcher_env(SHISO_ALLOWED_HOSTS="localhost,127.0.0.1", **self.env),
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        wait_until(self.healthy, "the platform to answer /healthz", timeout=90)

    def healthy(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.url}/healthz", timeout=2) as r:
                return bool(r.status == 200)
        except OSError:
            return False

    def stop(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait(timeout=30)
            self.proc = None


class Worker:
    """`manage.py run_worker`, the Temporal worker, or another of the worker commands; the schedules
    of the main one are off unless asked."""

    def __init__(self, command: str = "run_worker", **env: str) -> None:
        self.command, self.env = command, env
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "manage.py", self.command],
            cwd=PLATFORM_DIR,
            env=dispatcher_env(**self.env),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def stop(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait(timeout=30)
            self.proc = None


@pytest.fixture
def platform() -> Iterator[Platform]:
    server = Platform()
    server.start()
    yield server
    server.stop()


@pytest.fixture
def make_worker() -> Iterator[Callable[..., Worker]]:
    made: list[Worker] = []

    def make(command: str = "run_worker", **env: str) -> Worker:
        worker = Worker(command, **env)
        worker.start()
        made.append(worker)
        return worker

    yield make
    for worker in made:
        worker.stop()
