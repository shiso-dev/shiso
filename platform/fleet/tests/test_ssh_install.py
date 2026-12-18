"""A4: the ssh_install management command. The argv is exact, user input never reaches a shell
string unvalidated, and a host key that does not match is refused (against the fixture's sshd)."""

import io
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from django.core.management import call_command
from django.core.management.base import CommandError

from fleet.agents.management.commands import ssh_install

TOKEN = "B" * 43
URL = "https://shiso.example.com"
RELEASE_KEY = "Q" * 43 + "="
LINE = (
    "host-debian ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEXAMPLEEXAMPLEEXAMPLEEXAMPLEEXAMPLEEXAMPLE0"
)


def openssh_public_line(host: str) -> str:
    public = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH)
    )
    return f"{host} {public.decode()}"


@pytest.fixture
def identity(tmp_path: Path) -> Path:
    path = tmp_path / "id_ed25519"
    pem = Ed25519PrivateKey.generate().private_bytes(
        Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption()
    )
    path.write_bytes(pem)
    path.chmod(0o600)
    return path


def options(identity: Path, **override: Any) -> dict[str, Any]:
    return {
        "host": "host-debian", "user": "root", "identity_file": identity, "known_host": LINE,
        "token_stdin": True, "url": URL, **override,
    }  # fmt: skip


@pytest.fixture(autouse=True)
def token_on_stdin(monkeypatch):
    monkeypatch.setattr(ssh_install, "pinned_release_key", lambda: RELEASE_KEY)
    monkeypatch.setattr("sys.stdin", io.StringIO(TOKEN + "\n"))
    monkeypatch.delenv("SHISO_ENROLL_TOKEN", raising=False)


def test_the_remote_command_is_a_saved_installer_run_once_with_quoted_words():
    remote = ssh_install.remote_command(URL, sudo=False, release_key=RELEASE_KEY)
    assert remote.startswith("sh -c '") and remote.endswith("'")
    assert f"curl -fsSL {URL}/agent/v1/install.sh" in remote
    assert f'sh "$f" --token-file "$t" --url {URL}' in remote
    assert 'cat > "$t"' in remote  # the token arrives on stdin, into a private file
    assert "umask 077" in remote
    assert "|" not in remote  # not piped: a failed download must fail
    assert ssh_install.remote_command(URL, sudo=True, release_key=RELEASE_KEY).startswith(
        "sudo -n sh -c "
    )
    assert TOKEN not in remote


def test_build_argv_is_the_exact_list_with_strict_host_key_checking_and_key_login_only():
    argv = ssh_install.build_argv(
        host="host-debian", user="root", port=2222, identity="/k/id", known_hosts="/t/known_hosts",
        remote="REMOTE",
    )  # fmt: skip
    assert argv == [
        "ssh",
        "-F", "/dev/null",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "UserKnownHostsFile=/t/known_hosts",
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", "IdentitiesOnly=yes",
        "-o", "BatchMode=yes",
        "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no",
        "-o", "ClearAllForwardings=yes",
        "-o", "ConnectTimeout=15",
        "-i", "/k/id",
        "-p", "2222",
        "--",
        "root@host-debian",
        "REMOTE",
    ]  # fmt: skip


class FakeRun:
    def __init__(self, returncode: int = 0) -> None:
        self.returncode, self.known_hosts_text, self.mode = returncode, "", 0
        self.calls: list[tuple[list[str], dict[str, Any], Path]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[None]:
        path = Path(next(a for a in argv if a.startswith("UserKnownHostsFile=")).split("=", 1)[1])
        self.calls.append((argv, kwargs, path))
        self.known_hosts_text = path.read_text()
        self.mode = path.stat().st_mode & 0o777
        return subprocess.CompletedProcess(argv, self.returncode)


@pytest.fixture
def fake_run(monkeypatch) -> FakeRun:
    run = FakeRun()
    monkeypatch.setattr("fleet.agents.management.commands.ssh_install.subprocess.run", run)
    monkeypatch.setattr(
        "fleet.agents.management.commands.ssh_install.shutil.which", lambda name: "/usr/bin/ssh"
    )
    return run


def test_the_command_runs_ssh_with_an_argument_list_and_a_private_temporary_known_hosts(
    fake_run, identity
):
    call_command("ssh_install", **options(identity))
    ((argv, kwargs, known_hosts),) = fake_run.calls
    assert kwargs.get("shell") in (None, False) and isinstance(argv, list)
    assert argv[-2:] == [
        "root@host-debian",
        ssh_install.remote_command(URL, sudo=False, release_key=RELEASE_KEY),
    ]
    assert not any(TOKEN in word for word in argv)  # the local command line has no token ...
    assert kwargs["input"] == TOKEN + "\n"  # ... it travels on the ssh session's stdin
    assert argv[argv.index("-i") + 1] == str(identity.resolve())
    assert fake_run.known_hosts_text == LINE + "\n" and fake_run.mode == 0o600
    assert not known_hosts.exists() and not known_hosts.parent.exists()  # nothing is kept


def test_a_non_root_user_gets_sudo(fake_run, identity):
    call_command("ssh_install", **options(identity, user="deploy"))
    assert fake_run.calls[0][0][-1].startswith("sudo -n sh -c ")


def test_the_token_is_not_printed(fake_run, identity, capsys):
    call_command("ssh_install", **options(identity))
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err


@pytest.mark.parametrize(
    "override, message",
    [
        ({"host": "-oProxyCommand=evil"}, "--host"),
        ({"host": "h; rm -rf /"}, "--host"),
        ({"host": "h$(id)"}, "--host"),
        ({"user": "root;id"}, "--user"),
        ({"user": "-oBad"}, "--user"),
        ({"token": TOKEN}, "--token is not accepted"),
        ({"url": URL + "/path"}, "--url"),
        ({"url": "https://x.example.com; id"}, "--url"),
        ({"url": "file:///etc/passwd"}, "--url"),
        ({"port": 0}, "--port"),
        ({"known_host": "just-one-field"}, "--known-host"),
        ({"known_host": LINE + "\nother ssh-ed25519 AAAA"}, "--known-host"),
        ({"known_host": "@cert-authority * ssh-ed25519 AAAAC3"}, "--known-host"),
        ({"known_host": "|1|abc|def ssh-ed25519 AAAAC3"}, "--known-host"),
        ({"known_host": "host not-a-key-type AAAAC3"}, "--known-host"),
    ],
)
def test_anything_that_could_be_an_option_or_a_shell_word_is_refused_before_ssh(
    fake_run, identity, override, message
):
    with pytest.raises(CommandError, match=message):
        call_command("ssh_install", **options(identity, **override))
    assert fake_run.calls == []


def test_a_malformed_token_on_stdin_is_refused_before_ssh(fake_run, identity, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    with pytest.raises(CommandError, match="token is missing or malformed"):
        call_command("ssh_install", **options(identity))
    assert fake_run.calls == []


def test_the_token_can_come_from_the_environment(fake_run, identity, monkeypatch):
    monkeypatch.setenv("SHISO_ENROLL_TOKEN", "C" * 43)
    call_command("ssh_install", **options(identity, token_stdin=False))
    assert fake_run.calls[0][1]["input"] == "C" * 43 + "\n"
    assert not any("C" * 43 in word for word in fake_run.calls[0][0])


def test_a_missing_identity_file_is_refused(fake_run, tmp_path):
    with pytest.raises(CommandError, match="identity-file"):
        call_command("ssh_install", **options(tmp_path / "nope"))
    assert fake_run.calls == []


def test_ssh_exit_255_is_reported_as_a_connection_or_host_key_refusal(
    monkeypatch, fake_run, identity
):
    fake_run.returncode = 255
    with pytest.raises(CommandError, match="host key did not match"):
        call_command("ssh_install", **options(identity))
    assert not fake_run.calls[0][2].exists()  # the temporary file is gone even on failure


def test_a_failing_install_is_an_error(fake_run, identity):
    fake_run.returncode = 1
    with pytest.raises(CommandError, match="install failed"):
        call_command("ssh_install", **options(identity))


def fixture_sshd_reachable(host: str = "host-debian") -> bool:
    try:
        socket.create_connection((host, 22), timeout=2).close()
    except OSError:
        return False
    return True


@pytest.mark.skipif(
    not fixture_sshd_reachable(),
    reason="needs the fixture host: docker compose --profile hosts up -d host-debian",
)
def test_a_host_key_that_does_not_match_stops_the_connection_before_any_login(identity, capfd):
    with pytest.raises(CommandError, match="host key did not match"):
        call_command(
            "ssh_install", **options(identity, known_host=openssh_public_line("host-debian"))
        )
    # ssh itself says why (not merely "unreachable"), and it never got as far as a login
    stderr = capfd.readouterr().err
    assert "Host key verification failed" in stderr and "Permission denied" not in stderr
