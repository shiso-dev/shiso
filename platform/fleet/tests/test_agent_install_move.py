"""A server that moves to another SHISO: the administrator's yes for the old one goes before all
else, so wherever the installer is cut off, no order signed for the old SHISO counts here."""

import os
import subprocess
from pathlib import Path

import pytest

from fleet.tests.test_agent_install_again import INSTALL_SH, function

# What set_aside starts. Each first counts itself, and ends the shell at the step that a test names.
COMMANDS = "install cp rm mv systemctl sed cat".split()
STUB = """#!/bin/sh
n=$(($(/bin/cat "$COUNT") + 1))
echo "$n" >"$COUNT"
echo "{name} $*" >>"$COUNT.calls"
[ "$n" != "$STOP_AT" ] || {{ kill -9 "$PPID"; exit 1; }}
{do}
"""


@pytest.fixture
def server(tmp_path: Path) -> Path:
    conf = tmp_path / "etc"
    (conf / "jobs").mkdir(parents=True)
    (conf / "server.json").write_text('{"approval_keys":["the old key"]}')
    (conf / "helper.toml").write_text("")
    (conf / "agent.toml").write_text('platform_url = "https://old.example.com"\n')
    (conf / "jobs" / "deploy-acme.json").write_text("{}")
    (tmp_path / "deploy" / "41").mkdir(parents=True)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name in COMMANDS:
        do = f'exec /bin/{name} "$@"'
        if name == "install":
            do = f'mkdir -p "{tmp_path}/old/etc"'  # the real one gives the folder to root
        elif name == "systemctl":
            do = "exit 0"
        (stubs / name).write_text(STUB.format(name=name, do=do))
        (stubs / name).chmod(0o755)
    return tmp_path


def run(server: Path, body: str, stop_at: int = 0) -> subprocess.CompletedProcess[str]:
    count = server / "count"
    count.write_text("0")
    script = (
        f"set -eu\nCONF_DIR={server}/etc HELPER_CONF={server}/etc/helper.toml OLD_URL=\n"
        f"OLD_DIR={server}/old DEPLOY_DIR={server}/deploy HELPER_UNIT={server}/none TMP={server}\n"
        f"SETUP_DIR={server}/setup FETCH_DIR={server}/fetch\n"
        f"JOBS_LOCK={server}/jobs.lock\n"
        f"{function('say')}\n{function('allowed_before')}\n{function('drop_yes')}\n"
        f"{function('set_aside')}\n{body}"
    )
    env = {
        "PATH": f"{server}/stubs:{os.environ['PATH']}",
        "COUNT": str(count),
        "STOP_AT": str(stop_at),
    }
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=env)


def test_a_server_where_only_the_yes_is_left_belongs_to_another_shiso(server):
    for name in ("helper.toml", "agent.toml", "jobs/deploy-acme.json"):
        (server / "etc" / name).unlink()
    (server / "etc" / "jobs").rmdir()
    (server / "deploy" / "41").rmdir()
    (server / "deploy").rmdir()
    assert run(server, "allowed_before").returncode == 0
    (server / "etc" / "server.json").unlink()
    assert run(server, "allowed_before").returncode == 1


def test_wherever_a_move_is_cut_off_the_old_key_does_not_count(server):
    yes = server / "etc" / "server.json"
    lists = [server / "etc" / "helper.toml", server / "etc" / "jobs", server / "deploy"]
    assert run(server, "set_aside", stop_at=2).returncode != 0  # before the copy is there
    assert yes.exists() and all(path.exists() for path in lists), "taken away without a copy"
    step = 3
    while run(server, "set_aside", stop_at=step).returncode != 0:
        calls = (server / "count.calls").read_text().splitlines()
        if step == 3:  # just before the yes goes: nothing else is gone, the move starts again
            assert calls[-1] == f"rm -rf {yes}"
            assert yes.exists() and all(path.exists() for path in lists)
        else:
            assert not yes.exists(), calls[-1]
        assert (server / "etc" / "agent.toml").exists(), "the next run could not see that it moves"
        step += 1
        assert step < 40
    assert step > 5
    assert not yes.exists() and not any(path.exists() for path in lists)
    assert "the old key" in (server / "old" / "etc" / "server.json").read_text()


def test_the_new_address_is_written_after_the_old_yes_is_gone():
    main = INSTALL_SH.read_text().split("\nmain() {", 1)[1]
    assert main.index("  set_aside\n") < main.index('mv -f "$CONF.new" "$CONF"')


def test_the_text_of_the_setup_job_does_not_stay_for_the_next_shiso(server):
    (server / "setup").mkdir()
    (server / "setup" / "last.txt").write_text("of the old one")
    done = run(server, "set_aside")
    assert done.returncode == 0, done.stderr
    assert not (server / "setup" / "last.txt").exists()
    assert (server / "old" / "setup-last.txt").read_text() == "of the old one"
    calls = (server / "count.calls").read_text()
    assert "systemctl stop shiso-job-setup-server.service" in calls


def test_a_server_where_only_the_setup_jobs_text_is_left_moves_it_too(server):
    for name in ("server.json", "helper.toml", "agent.toml", "jobs/deploy-acme.json"):
        (server / "etc" / name).unlink()
    (server / "etc" / "jobs").rmdir()
    (server / "deploy" / "41").rmdir()
    (server / "deploy").rmdir()
    (server / "setup").mkdir()
    (server / "setup" / "last.txt").write_text("of the old one")
    assert run(server, "allowed_before").returncode == 0


def test_the_fetched_code_of_the_old_shiso_does_not_stay_for_the_next(server):
    """Also where the fetch job could not be removed: the stub of the agent fails for every job."""
    (server / "fetch" / "e41" / "ready").mkdir(parents=True)
    done = run(server, "set_aside")
    assert done.returncode == 0, done.stderr
    assert not (server / "fetch").exists()
    assert (server / "old" / "shiso-fetch" / "e41" / "ready").is_dir()


def test_the_setup_job_goes_without_a_command_that_does_not_know_it(server):
    units = server / "units"
    units.mkdir()
    for job in ("setup-server", "deploy-acme"):
        (units / f"shiso-job-{job}.service").write_text("")
    agent = server / "agent.new"
    agent.write_text(f'#!/bin/sh\necho "$*" >>{server}/asked\n')
    agent.chmod(0o755)
    body = function("set_aside").replace("/etc/systemd/system", str(units))
    done = run(server, f"BIN={server}/agent\n{function('marked')}\n{body}\nset_aside")
    assert done.returncode == 0, done.stderr
    assert (server / "asked").read_text() == "job remove deploy --name acme\n"
    assert not list(units.iterdir())
    assert "failed" not in done.stdout + done.stderr
