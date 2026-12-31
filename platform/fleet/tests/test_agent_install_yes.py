"""`--approval-key`: the installer asks for the yes of the server's administrator, with the agent's
own command `job allow server`. It never answers for him, unless the command said `--allow-jobs`."""

import base64
import fcntl
import os
import select
import signal
import subprocess
import termios
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from fleet.tests import test_agent_install_trust as trust
from fleet.tests.test_agent_install_again import function, install_over, went_on

INSTALL_SH = trust.INSTALL_SH
ROOT = INSTALL_SH.parents[4]
KEY = base64.b64encode(bytes(range(1, 33))).decode()
OTHER = base64.b64encode(bytes(range(33, 65))).decode()
URL = "https://shiso.example.com"
LATER = f"sudo shiso-agent job allow server --approval-key {KEY}"

# The agent's command, as far as the installer can tell: it shows a text, asks, and writes on "yes".
AGENT = """#!/bin/sh
echo "$*" >>"$DIR/calls"
echo "THE TEXT OF THE YES"
printf 'Type yes to go on: '
read -r answer || exit 1
[ "$answer" = yes ] || exit 1
echo written >"$DIR/server.json"
"""


def yes_file(*keys: str) -> str:
    """server.json as the agent writes it."""
    listed = ",".join(f'"{key}"' for key in keys)
    return f'{{"version":1,"approval_keys":[{listed}],"since":"2026-01-01T00:00:00Z"}}\n'


def refused(tmp_path, *args: str) -> str:
    """Refused before anything was downloaded or changed."""
    private, pinned = trust.keypair()
    run = trust.run_installer(tmp_path, trust.release_files(signer=private), *args, key=pinned)
    assert run.returncode != 0 and run.requests == [] and run.calls == [], run.stderr
    assert run.token_file.exists()
    assert "unknown option" not in run.stderr
    return run.stderr


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "not base64!",
        base64.b64encode(bytes(range(1, 32))).decode(),  # 31 bytes
        base64.b64encode(bytes(32)).decode(),  # the all-zero key
        KEY[:-2] + "B=",  # the same bytes written another way: the agent refuses it
        f"{KEY},{KEY}",
    ],
)
def test_a_malformed_approval_key_is_refused_before_anything_changes(tmp_path, bad):
    assert "--approval-key" in refused(tmp_path, "--approval-key", bad)


def test_allow_jobs_without_a_key_is_refused_before_anything_changes(tmp_path):
    assert "--approval-key" in refused(tmp_path, "--allow-jobs")


def test_a_key_without_the_helper_is_refused_before_anything_changes(tmp_path):
    """`job allow server` needs the helper."""
    assert "--without-helper" in refused(tmp_path, "--approval-key", KEY, "--without-helper")


def test_a_good_key_goes_on(tmp_path, monkeypatch):
    run = install_over(tmp_path, monkeypatch, "exit 1", "9.9.9", "--approval-key", KEY)
    assert went_on(run), run.stderr


def test_the_options_are_in_the_usage_text():
    done = subprocess.run(["sh", str(INSTALL_SH)], capture_output=True, text=True, check=False)
    assert "[--approval-key KEY [--allow-jobs]]" in done.stderr


def test_nothing_that_shiso_shows_answers_for_the_administrator():
    shown = [*(ROOT / "platform").rglob("*.py"), *(ROOT / "platform").rglob("*.xml")]
    shown += (ROOT / "web" / "src").rglob("*.ts*")
    assert len(shown) > 100
    assert not [p for p in shown if "test" not in p.name and "--allow-jobs" in p.read_text()]


# --- the question ----


class Asked:
    """The installer's last step, on a terminal of its own (or on none)."""

    def __init__(self, tmp_path: Path, *, terminal: bool = True, **variables: str) -> None:
        self.tmp_path = tmp_path
        agent = tmp_path / "shiso-agent"
        agent.write_text(AGENT)
        agent.chmod(0o755)
        values = {"BIN": agent, "CONF_DIR": tmp_path, "APPROVAL_KEY": KEY, "ALLOW_JOBS": ""}
        values |= {"TOKEN_FILE": "", **variables}
        script = "\n".join(
            ["set -eu", *(f"{name}='{value}'" for name, value in values.items())]
            + [function(name) for name in ("say", "die", "yes_has_key", "ask_yes")]
            + ["exec </dev/null", "ask_yes", "echo ENDED"]
        )
        # One end stays open here: with none, reading fails until the installer opens /dev/tty.
        self.master, self.slave = os.openpty()

        def own_the_terminal() -> None:
            # A test run in the background starts with Ctrl-C ignored, which no terminal does.
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.setsid()
            if terminal:
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        self.process = subprocess.Popen(
            ["sh", "-c", script], stdin=self.slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, preexec_fn=own_the_terminal, env={**os.environ, "DIR": str(tmp_path)},
        )  # fmt: skip
        self.shown = ""
        self.hung_up = False

    def close(self) -> None:
        """Whatever a failed test left waiting at the terminal would hold up the whole run."""
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait()
        os.close(self.slave)
        if not self.hung_up:
            os.close(self.master)

    def hang_up(self) -> None:
        os.close(self.master)
        self.hung_up = True

    def wait_for_the_question(self) -> None:
        until = time.monotonic() + 30
        while "Type yes to go on:" not in self.shown:
            assert time.monotonic() < until, self.shown
            if select.select([self.master], [], [], 1)[0]:
                self.shown += os.read(self.master, 4096).decode()

    def end(self) -> str:
        """It ends with success; what the installer itself said."""
        out, err = self.process.communicate(timeout=30)
        assert self.process.returncode == 0 and out.endswith("ENDED\n"), (out, err)
        return out

    @property
    def calls(self) -> list[str]:
        path = self.tmp_path / "calls"
        return path.read_text().splitlines() if path.exists() else []

    @property
    def allowed(self) -> bool:
        return (self.tmp_path / "server.json").exists()


@pytest.fixture
def ask(tmp_path) -> Iterator[Callable[..., Asked]]:
    made: list[Asked] = []

    def one(**options: Any) -> Asked:
        made.append(Asked(tmp_path, **options))
        return made[-1]

    yield one
    for asked in made:
        asked.close()


def test_yes_on_the_terminal_allows(ask):
    asked = ask()
    asked.wait_for_the_question()
    os.write(asked.master, b"yes\n")
    assert LATER not in asked.end()
    assert asked.allowed and asked.calls == [f"job allow server --approval-key {KEY}"]
    assert "THE TEXT OF THE YES" in asked.shown


@pytest.mark.parametrize("typed", [b"\n", b"y\n", b"YES \n", b"\x04", b"\x03", None])
def test_any_other_answer_leaves_the_server_watching_and_names_the_line(ask, typed):
    asked = ask()
    asked.wait_for_the_question()
    if typed is None:
        asked.hang_up()
    else:
        os.write(asked.master, typed)
    assert LATER in asked.end()
    assert not asked.allowed


def test_without_a_terminal_nothing_is_asked(ask):
    asked = ask(terminal=False)
    assert LATER in asked.end()
    assert not asked.allowed and asked.calls == []


def test_an_unattended_installation_is_no_even_on_a_terminal(ask):
    asked = ask(TOKEN_FILE="/root/enrol.token")
    assert LATER in asked.end()
    assert not asked.allowed and asked.calls == []


def test_allow_jobs_is_a_yes_without_a_question(ask):
    asked = ask(terminal=False, ALLOW_JOBS="1", TOKEN_FILE="/root/enrol.token")
    assert LATER not in asked.end()
    assert asked.allowed and asked.calls == [f"job allow server --approval-key {KEY}"]


def test_an_allow_jobs_that_did_not_work_is_not_called_success(ask):
    asked = ask(terminal=False, ALLOW_JOBS="1", BIN="/bin/false")
    out, err = asked.process.communicate(timeout=30)
    assert asked.process.returncode == 1 and "ENDED" not in out and LATER in err


def test_an_allow_jobs_that_failed_after_the_yes_says_that_the_yes_is_written(ask, tmp_path):
    """`job allow server` writes the yes first, then the job that sets up environments."""
    half = tmp_path / "half"
    writes = f"printf '%s' '{yes_file(KEY)}' >\"$DIR/server.json\""
    half.write_text(f"#!/bin/sh\ncat >/dev/null\n{writes}\nexit 1\n")
    half.chmod(0o755)
    asked = ask(terminal=False, ALLOW_JOBS="1", BIN=str(half))
    out, err = asked.process.communicate(timeout=30)
    assert asked.process.returncode == 1 and "your yes is written" in err and LATER in err
    assert "could not be allowed" not in err


def test_it_asks_when_the_agent_is_installed_and_works():
    main = INSTALL_SH.read_text().split("\nmain() {", 1)[1].split("\n}", 1)[0]
    assert main.index('say "done: shiso-agent.service is active') < main.index("\n    ask_yes")


# --- the same SHISO, another one, and a server without the option ----


def whose(tmp_path: Path, key: str, yes: str = "", moved: str = "", url: str = URL) -> str:
    """What the installer makes of a server of `URL` that is enrolled and is installed again."""
    etc, new = tmp_path / "etc", tmp_path / "new"
    etc.mkdir(exist_ok=True)
    new.mkdir(exist_ok=True)
    (etc / "agent.toml").write_text(f'platform_url = "{URL}"\n')
    if yes:
        (etc / "server.json").write_text(yes)
    if moved:
        (new / "moved").write_text(moved + "\n")
    values = {
        "CONF_DIR": etc, "CONF": etc / "agent.toml", "HELPER_CONF": etc / "helper.toml",
        "ENROLLED": etc / "enrolled.json", "STATE_DIR": tmp_path / "state", "NEW_DIR": new,
        "OLD_DIR": tmp_path / "old", "DEPLOY_DIR": tmp_path / "deploy",
        "FETCH_DIR": tmp_path / "fetch",
        "SETUP_DIR": tmp_path / "setup", "URL": url, "APPROVAL_KEY": key, "REPLACE": "1",
    }  # fmt: skip
    names = ("die", "enrolled", "lower", "allowed_before", "yes_has_key", "rekeyed", "whose_server")
    script = "\n".join(
        ["set -eu", *(f"{name}='{value}'" for name, value in values.items())]
        + [function(name) for name in names]
        + ["whose_server", 'echo "${MOVE:-stays} ${REKEY:-}"']
    )
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.mark.parametrize("keys", [(KEY,), (OTHER, KEY)])
def test_installed_again_by_the_same_shiso_the_yes_stays_and_nothing_is_asked(tmp_path, ask, keys):
    assert whose(tmp_path, KEY, yes=yes_file(*keys)) == "stays"
    (tmp_path / "server.json").write_text(yes_file(*keys))
    asked = ask()
    assert LATER not in asked.end()
    assert asked.calls == [] and (tmp_path / "server.json").read_text() == yes_file(*keys)


def test_the_same_address_with_another_key_is_treated_like_a_move(tmp_path):
    assert whose(tmp_path, KEY, yes=yes_file(OTHER)) == "1 1"


def test_a_move_for_another_key_that_was_cut_off_goes_on_as_one(tmp_path):
    """The old yes goes first; the record of the move is written before it."""
    assert whose(tmp_path, KEY, moved=URL) == "1 1"


def test_a_server_that_never_had_a_yes_stays_and_is_asked(tmp_path):
    assert whose(tmp_path, KEY) == "stays"


def test_another_address_is_a_move_as_before(tmp_path):
    assert whose(tmp_path, KEY, yes=yes_file(KEY), url="https://new.example.com") == "1"


def test_before_the_token_it_says_how_to_keep_what_was_allowed():
    main = INSTALL_SH.read_text().split("\nmain() {", 1)[1]
    before = main.split("Enrolment token", 1)[0]
    assert "the same SHISO with a new key, stop here" in before


def test_without_the_option_the_same_address_stays_as_today(tmp_path):
    assert whose(tmp_path, "", yes=yes_file(OTHER)) == "stays"


def test_a_cut_off_move_for_another_key_goes_on_without_the_option_too(tmp_path):
    """Otherwise the lists that were not set aside yet would count for the new SHISO."""
    assert whose(tmp_path, "", moved=URL) == "1 1"


def test_a_cut_off_move_from_another_address_is_no_move_for_a_key(tmp_path):
    assert whose(tmp_path, "", moved="https://old.example.com") == "stays"


def test_without_the_option_nothing_is_asked_or_said(ask):
    asked = ask(APPROVAL_KEY="")
    assert asked.end() == "ENDED\n"
    assert asked.calls == []
