"""Run the agent's one-line install once over SSH.

Key-based login only, the host key checked against a known_hosts line the operator supplies, and
nothing kept: the line goes to a temporary file that is deleted afterwards, the private key is read
by ssh from where it already is, and the token exists only in this process's memory, on the ssh
session's stdin and in a 0600 file on the host that the installer deletes. It is never on a command
line, locally or remotely, where every local user could read it while the install runs
(decision 0029).
No part of the ssh command line is built by string interpolation of user input into a shell: the
arguments are validated, ssh gets an argument list, and the remote command contains only
validated, quoted words and no secret.
"""

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from fleet.agents.services import pinned_release_key

HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
USER_RE = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
URL_RE = re.compile(r"https?://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
TOKEN_ENV = "SHISO_ENROLL_TOKEN"
KEY_TYPE_RE = re.compile(r"(?:ssh-|ecdsa-|sk-)[a-z0-9@.-]+")


def remote_command(url: str, *, sudo: bool, release_key: str, replace: bool = False) -> str:
    """`[sudo -n] sh -c '<script>'` for the remote login shell. The script, which runs as root,
    saves the token from its stdin to a private file, saves the installer and runs it with
    --token-file (the installer checks the file and deletes it). The installer is saved and then
    run, not piped into sh: with a pipe a failed download would hand sh an empty script, which
    succeeds. `release_key` is public and pinned: the installer refuses a release it did not sign
    (decision 0155)."""
    script = (
        'set -e; umask 077; t=$(mktemp); f=$(mktemp); trap \'rm -f "$t" "$f"\' EXIT; '
        'cat > "$t"; '
        f'curl -fsSL {shlex.quote(url + "/agent/v1/install.sh")} -o "$f"; '
        f'sh "$f" --token-file "$t" --url {shlex.quote(url)} '
        f"--release-key {shlex.quote(release_key)}"
        f"{' --replace' if replace else ''}"
    )
    return f"{'sudo -n ' if sudo else ''}sh -c {shlex.quote(script)}"


def build_argv(
    *, host: str, user: str, port: int, identity: str, known_hosts: str, remote: str
) -> list[str]:
    """The exact ssh argument list. StrictHostKeyChecking=yes with a private known_hosts file means
    an unknown or changed host key stops the connection before any credential is offered."""
    return [
        "ssh",
        "-F", "/dev/null",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", "IdentitiesOnly=yes",
        "-o", "BatchMode=yes",
        "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no",
        "-o", "ClearAllForwardings=yes",
        "-o", "ConnectTimeout=15",
        "-i", identity,
        "-p", str(port),
        "--",
        f"{user}@{host}",
        remote,
    ]  # fmt: skip


def known_host_line(value: str) -> str:
    """One known_hosts entry: `<host> <key type> <base64 key> [comment]`, no markers, no newline."""
    fields = value.strip().split()
    if (
        "\n" in value.strip()
        or "\r" in value
        or "\0" in value
        or len(fields) < 3
        or not KEY_TYPE_RE.fullmatch(fields[1])
        or fields[0].startswith(("@", "|"))
    ):
        raise CommandError("--known-host must be one plain known_hosts line: HOST KEYTYPE KEY.")
    return value.strip() + "\n"


def read_token(options: dict[str, Any]) -> str:
    if options["token"] is not None:
        raise CommandError(
            "--token is not accepted: a command line is readable by every local user. "
            f"Set {TOKEN_ENV} or use --token-stdin."
        )
    token = sys.stdin.readline() if options["token_stdin"] else os.environ.get(TOKEN_ENV, "")
    return token.strip()


def check_inputs(host: str, user: str, port: int, url: str, token: str) -> None:
    if not HOST_RE.fullmatch(host):
        raise CommandError("--host is not a host name or IPv4 address.")
    if not USER_RE.fullmatch(user):
        raise CommandError("--user is not a plain user name.")
    if not 1 <= port <= 65535:
        raise CommandError("--port is out of range.")
    if not URL_RE.fullmatch(url):
        raise CommandError("--url must be scheme://host[:port] with no path.")
    if not TOKEN_RE.fullmatch(token):
        raise CommandError("The enrolment token is missing or malformed.")


def run_install(
    host: str, user: str, port: int, identity: Path, line: str, token: str, remote: str
) -> int:
    """Run the install over ssh with a private known_hosts file; returns ssh's exit status."""
    with tempfile.TemporaryDirectory(prefix="shiso-ssh-") as tmp:  # 0700, removed on exit
        known_hosts = Path(tmp) / "known_hosts"
        known_hosts.write_text(line, encoding="utf-8")
        known_hosts.chmod(0o600)
        argv = build_argv(
            host=host,
            user=user,
            port=port,
            identity=str(identity),
            known_hosts=str(known_hosts),
            remote=remote,
        )
        return subprocess.run(argv, input=token + "\n", text=True, check=False).returncode


class Command(BaseCommand):
    help = "Run the agent install line once on a host over SSH (key login, verified host key)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--host", required=True)
        parser.add_argument("--user", required=True)
        parser.add_argument("--port", type=int, default=22)
        parser.add_argument("--identity-file", required=True, type=Path)
        parser.add_argument(
            "--known-host",
            required=True,
            help='the host\'s known_hosts line, e.g. "host ssh-ed25519 AAAA..."',
        )
        parser.add_argument("--token", default=None, help=argparse.SUPPRESS)  # refused, see handle
        parser.add_argument(
            "--token-stdin",
            action="store_true",
            help=f"read the token from the first line of stdin (default: ${TOKEN_ENV})",
        )
        parser.add_argument("--url", required=True, help="platform URL, scheme://host[:port]")
        parser.add_argument(
            "--replace",
            action="store_true",
            help="connect a host again that has an agent: its agent gets a new identity",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        host, user, url = (options[k] for k in ("host", "user", "url"))
        token = read_token(options)
        check_inputs(host, user, options["port"], url, token)
        identity = options["identity_file"].expanduser().resolve()
        if not identity.is_file():
            raise CommandError(f"--identity-file {identity} is not a file.")
        line = known_host_line(options["known_host"])
        key = pinned_release_key()
        if key is None:
            raise CommandError("there is no release public key to pin (has the agent been built?).")
        if shutil.which("ssh") is None:
            raise CommandError("the ssh client is not installed (openssh-client).")
        remote = remote_command(
            url, sudo=user != "root", release_key=key, replace=options["replace"]
        )
        status = run_install(host, user, options["port"], identity, line, token, remote)
        if status == 255:
            raise CommandError(
                "ssh could not connect or the host key did not match --known-host; "
                "nothing was installed."
            )
        if status != 0:
            raise CommandError(f"the install failed on the host (exit status {status}).")
        self.stdout.write(f"Installed the agent on {host}.")
