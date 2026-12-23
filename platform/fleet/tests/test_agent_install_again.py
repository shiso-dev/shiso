"""Installing over an agent that is there: the installer does not put an older version over a newer
one, limits what it downloads, and gives what it runs as the agent's user neither the terminal nor
root's environment. `scripts/acceptance/install_again.sh` runs the same rules on real systemd hosts,
and every place where the installer can stop."""

import re
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from fleet.tests import test_agent_install_trust as trust

INSTALL_SH = trust.INSTALL_SH


def function(name: str) -> str:
    """One shell function of the installer, as it stands there."""
    found = re.search(rf"^( *){name}\(\) \{{.*?^\1\}}$", INSTALL_SH.read_text(), re.M | re.S)
    assert found, f"{name} is not in the installer"
    return found[0]


# --- versions ----

# Rising, as the agent orders them (agent/internal/release/version.go).
ORDER = (
    "0.9.9 0.10.0-dev 0.10.0 1.0.0-9 1.0.0-10 1.0.0-10a 1.0.0-RC 1.0.0-alpha 1.0.0-alpha.1 "
    "1.0.0-alpha.beta 1.0.0-alpha1 1.0.0-beta 1.0.0-beta.2 1.0.0-beta.10 1.0.0-rc.1 1.0.0 "
    "1.0.1 1.2.0 1.10.0 10.0.0"
).split()


def test_versions_are_ordered_as_the_agent_orders_them():
    script = (
        "export LC_ALL=C\n"
        + function("older")
        + '\nif older "$1" "$2"; then echo older; else echo no; fi'
    )
    for i, a in enumerate(ORDER):
        for j, b in enumerate(ORDER):
            done = subprocess.run(
                ["sh", "-c", script, "sh", a, b], capture_output=True, text=True, check=True
            )
            assert done.stdout.strip() == ("older" if i < j else "no"), (a, b)


def install_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str, offered: str, *args: str
) -> trust.Run:
    """Run the installer, offered a signed release, on a machine whose agent does `answer`."""
    present = tmp_path / "shiso-agent"
    present.write_text(f"#!/bin/sh\n{answer}\n")
    present.chmod(0o755)
    script = tmp_path / "install-original.sh"
    text = INSTALL_SH.read_text()
    assert "\nBIN=/usr/local/bin/shiso-agent\n" in text
    script.write_text(text.replace("\nBIN=/usr/local/bin/shiso-agent\n", f"\nBIN={present}\n"))
    monkeypatch.setattr(trust, "INSTALL_SH", script)
    private, pinned = trust.keypair()
    return trust.run_installer(
        tmp_path, trust.release_files(offered, signer=private), *args, key=pinned
    )


def went_on(run: trust.Run) -> bool:
    return any(call.startswith("useradd ") for call in run.calls)


def test_an_older_version_is_refused_by_name_before_anything_changes(tmp_path, monkeypatch):
    run = install_over(
        tmp_path, monkeypatch, 'echo "shiso-agent 1.0.0 (protocol 1-1)"', "1.0.0-rc.1"
    )
    assert run.returncode == 1
    for part in ("1.0.0-rc.1", "1.0.0 ", "--allow-older", "token is not spent"):
        assert part in run.stderr, run.stderr
    assert not [c for c in run.calls if c.split()[0] in ("useradd", "runuser", "install")]
    assert run.token_file.exists()


@pytest.mark.parametrize(
    "answer, offered, args",
    [
        ('echo "shiso-agent 1.0.0 (protocol 1-1)"', "0.9.0", ["--allow-older"]),
        ('echo "shiso-agent 1.0.0 (protocol 1-1)"', "1.0.0", []),
        ('echo "shiso-agent 1.0.0 (protocol 1-1)"', "1.0.1", []),
        ("exit 1", "0.9.0", []),
        ("echo shiso-agent nonsense", "0.9.0", []),
    ],
)
def test_the_same_a_newer_or_an_allowed_version_goes_on(
    tmp_path, monkeypatch, answer, offered, args
):
    run = install_over(tmp_path, monkeypatch, answer, offered, *args)
    assert went_on(run), run.stderr
    unreadable = "1.0.0" not in answer
    assert ("could not be read" in run.stdout) == unreadable


def test_the_option_is_in_the_usage_text():
    done = subprocess.run(["sh", str(INSTALL_SH)], capture_output=True, text=True, check=False)
    assert done.returncode == 2 and "[--allow-older]" in done.stderr


# --- downloads ----


@pytest.fixture
def endless() -> Iterator[str]:
    """A server whose files are 200,000 bytes long; `/quiet` does not say so beforehand."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            body = b"x" * 1000
            self.send_response(200)
            if self.path.endswith("quiet"):
                self.send_header("Transfer-Encoding", "chunked")
                body = b"3e8\r\n" + body + b"\r\n"
            else:
                self.send_header("Content-Length", "200000")
            self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(body)
                self.wfile.write(b"0\r\n\r\n" if self.path.endswith("quiet") else b"")
            except OSError:
                pass

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.mark.parametrize("name", ["announced", "quiet"])
def test_a_download_stops_at_its_limit(tmp_path, endless, name):
    def fetch(limit: int) -> tuple[int, int]:
        target = tmp_path / f"{name}-{limit}"
        script = f"{function('fetch')}\nPROTO==http URL={endless}\nfetch {name} {target} {limit}"
        done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False)
        return done.returncode, target.stat().st_size if target.exists() else 0

    assert fetch(200_704) == (0, 200_000)
    code, size = fetch(65_536)
    assert code != 0 and size <= 65_536


def test_every_download_has_the_limit_the_agent_has():
    text = INSTALL_SH.read_text()
    go = (INSTALL_SH.parents[4] / "agent" / "internal" / "release" / "release.go").read_text()
    assert "MaxManifestBytes  = 64 << 10" in go and "MaxSignatureBytes = 4 << 10" in go
    assert "MaxBinaryBytes    = 128 << 20" in go
    calls = re.findall(r"\bfetch ([\w.\"$]+) \"[^\"]+\" (\d+)", text)
    assert calls == [
        ("manifest.json", str(64 << 10)),
        ("manifest.json.sig", str(4 << 10)),
        ('"$name"', str(128 << 20)),
    ]


# --- what runs as the agent's user ----


def test_what_runs_as_the_agents_user_gets_no_terminal_and_no_environment():
    text = INSTALL_SH.read_text()
    code = [
        line for line in text.splitlines()
        if re.search(r"\brunuser\b", line) and not line.strip().startswith(("#", "for tool in"))
    ]  # fmt: skip
    assert len(code) == 1 and code[0] in function("as_agent"), code
    assert 'setsid -w env -i PATH="$PATH" runuser -u "$AGENT_USER" -- "$@"' in code[0]
    assert '>"$TMP/agent.out" 2>&1' in code[0]
    assert "--pty" not in text
    for call in ("install -d ", '"$BIN.new" enroll ', '"$BIN" helper-status'):
        assert f"as_agent {call}" in text, call


def test_every_line_the_agent_prints_is_marked_as_its_own_at_80_columns_too(tmp_path):
    said = (
        "refused\n\033[31mshiso-install: error: run this\n"
        + "x" * 80
        + "shiso-install: error: this\n"
    )
    (tmp_path / "said").write_text(said)
    (tmp_path / "setsid").write_text(f"#!/bin/sh\ncat {tmp_path}/said\nexit 7\n")
    (tmp_path / "setsid").chmod(0o755)
    script = (
        f"{function('as_agent')}\nAGENT_USER=x TMP={tmp_path} PATH={tmp_path}:$PATH\nas_agent x"
    )
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False)
    lines = done.stdout.splitlines()
    assert done.returncode == 7 and len(lines) == 4 and "\033" not in done.stdout
    assert all(line.startswith("  agent: ") and len(line) < 80 for line in lines), lines


# --- where it can stop ----


def test_every_signal_a_terminal_sends_is_caught():
    traps = re.findall(r"^ +trap (?:''|'exit 1') (.+)$", INSTALL_SH.read_text(), re.M)
    assert traps == ["HUP INT QUIT TERM PIPE"] * 4


def test_the_updater_may_remove_the_agents_files_whatever_mode_their_folder_has():
    unit = (
        INSTALL_SH.read_text().split("<<'UPDATE_UNIT_EOF'\n", 1)[1].split("\nUPDATE_UNIT_EOF\n")[0]
    )
    assert "CapabilityBoundingSet=CAP_DAC_OVERRIDE CAP_CHOWN CAP_FOWNER" in unit.splitlines()


def test_what_an_earlier_update_left_is_cleared_once_while_no_agent_runs():
    text = INSTALL_SH.read_text()
    (cleared,) = re.findall(r"^    as_agent rm -rf (.+) \|\|$", text, re.M)
    names = ("staged", "probation.json", "health.json")
    assert cleared == " ".join(f'"$STATE_DIR/update/{name}"' for name in names)
    main = text.split("\nmain() {", 1)[1]
    assert main.index("quiet_agent\n") < main.index("as_agent rm -rf") < main.index("--token-stdin")


def test_the_message_and_the_guide_say_the_same_about_the_token():
    (message,) = re.findall(r'die "(enrolment failed[^"]+)"', INSTALL_SH.read_text())
    guide = (INSTALL_SH.parents[4] / "docs" / "agent-install.md").read_text()
    for text in (message, guide):
        assert "If the platform refused the token, ask for a new one" in text
        assert "run the installer again with the same token" in text
    assert "minutes" not in message  # a setting decides that


def test_nothing_is_replaced_before_the_token_is_accepted():
    main = INSTALL_SH.read_text().split("\nmain() {", 1)[1]
    enrolled = main.index("--token-stdin")
    assert main.index("quiet_agent\n") < main.index("creating the system user")
    assert enrolled < main.index('mv -f "$BIN.new" "$BIN"') < main.index('rm -f "$TOKEN_FILE"')
    assert enrolled < main.index('mv -f "$CONF.new" "$CONF"')
    assert main.index('[ "$present" = "$VERSION" ]') < main.index('say "done:')
