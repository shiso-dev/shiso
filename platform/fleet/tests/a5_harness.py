"""a5_harness: the part that needs fleet (MOD1 part 4b)."""

import signal
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from base.accounts.models import User
from base.tests.a5_harness import Platform, agent_binary
from base.tests.a5_harness import platform as platform
from base.tests.outbox_helpers import admin_and_client as admin_and_client
from fleet.agents import services
from fleet.agents.models import Host


class Agent:
    """The built agent enrolled against `platform`, with its state directory in `tmp`."""

    def __init__(self, tmp: Path, platform: Platform, admin: User, name: str = "fixture") -> None:
        tmp.mkdir(parents=True, exist_ok=True)
        self.state = tmp / "state"
        self.config = tmp / "agent.toml"
        self.log_path = tmp / "agent.log"
        self.proc: subprocess.Popen[bytes] | None = None
        self.host = services.create_host(admin, f"{name}-{tmp.name}"[:100])
        _, token = services.issue_enrollment_token(admin, self.host)
        self.config.write_text(f'platform_url = "{platform.url}"\nstate_dir = "{self.state}"\n')
        done = subprocess.run(
            [str(agent_binary()), "enroll", "--config", str(self.config), "--token-stdin"],
            input=token + "\n",
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 0, done.stderr
        self.host = Host.objects.get(pk=self.host.pk)
        self.agent_id = self.host.agents.get(revoked_at=None).pk

    def start(self) -> None:
        log = self.log_path.open("ab")
        self.proc = subprocess.Popen(
            [str(agent_binary()), "run", "--config", str(self.config)],
            stdout=log,
            stderr=subprocess.STDOUT,
        )

    def kill9(self) -> None:
        """SIGKILL: no shutdown code runs, exactly like a power cut for the process."""
        assert self.proc is not None
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait(timeout=30)
        self.proc = None

    def stop(self) -> None:
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=45)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=30)
            self.proc = None

    def log(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""

    def runs(self, name: str) -> list[str]:
        """Lines of markers/<name>.runs: one per time the effect began."""
        path = self.state / "markers" / f"{name}.runs"
        return path.read_text().splitlines() if path.exists() else []

    def marker(self, name: str) -> str | None:
        path = self.state / "markers" / name
        return path.read_text().strip() if path.exists() else None


@pytest.fixture
def make_agent(
    tmp_path: Path, platform: Platform, admin_and_client: Any
) -> Iterator[Callable[[str], Agent]]:
    made: list[Agent] = []

    def make(name: str = "a") -> Agent:
        agent = Agent(tmp_path / name, platform, admin_and_client[0], name)
        made.append(agent)
        return agent

    yield make
    for agent in made:
        agent.stop()
