"""The one way Git is called."""

import contextlib
import json
import re
import shlex
import socket
import struct
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import IO, Any

from source.git_service.processes import end, finish, start
from source.git_service.rules import LARGEST_MESSAGE, Call, Refused

SETTINGS = (
    "core.hooksPath=/dev/null",
    "credential.helper=",
    "protocol.allow=never",
    "protocol.https.allow=always",
    "protocol.ssh.allow=always",
    "http.followRedirects=false",
    "fetch.fsckObjects=true",
    "fetch.unpackLimit=1",  # what comes is always one pack, never thousands of files
    "gc.auto=0",
    "pack.threads=1",
    "pack.windowMemory=64m",
    "maintenance.auto=false",
)
ENVIRONMENT = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LC_ALL": "C",  # FAILURES below reads what Git says
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_NO_REPLACE_OBJECTS": "1",  # a commit is what its number says
}
# What Git, ssh and curl say, and what SHISO says for it. A host can write into this text, so only
# the reason is passed on, never the text. The first that fits counts.
FAILURES = [
    (re.compile(pattern), reason)
    for pattern, reason in (
        (r"Host key verification failed|[Cc]ertificate", "host_unknown"),
        (r"mismatched algorithms|unknown object format", "sha256"),
        (r"returned error: 30\d|from redirection", "redirect"),
        (r"couldn't find remote ref", "branch_gone"),
        (r"Permission denied \(", "key_refused"),
        (
            r"not found|does not appear to be a git repository|could not be found"
            r"|could not read Username|returned error: 40[134]",
            "not_found",
        ),
        (
            r"[Cc]onnection (refused|timed out|closed|reset)|[Cc]ould ?n.t connect|unreachable"
            r"|No route to host|Failed to connect|Could not resolve",
            "unreachable",
        ),
    )
]
QUOTED = re.compile(r"'[^'\n]*'")  # the address, which could fit by accident
ADD_KEY, DONE = 17, 6  # ssh-agent's protocol: "add identity" and "success"


def _give_key(process: subprocess.Popen[bytes], path: Path, key: bytes, deadline: float) -> None:
    """Tell the agent the key over its socket. ssh-add would do the same, but for that moment the
    key would lie in a process that others of the same user may look into. Those others can also
    listen at `path`: the key goes out only when the listener is the process of this agent."""
    message = bytes([ADD_KEY]) + key
    with socket.socket(socket.AF_UNIX) as agent:
        agent.settimeout(10)
        while True:
            try:
                agent.connect(str(path))
                break
            except OSError:
                if process.poll() is not None:
                    raise Refused("failed") from None
                if time.monotonic() > deadline:
                    raise Refused("time") from None
                time.sleep(0.01)
        peer = agent.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        if struct.unpack("3i", peer)[0] != process.pid:
            raise Refused("failed")
        agent.sendall(struct.pack(">I", len(message)) + message)
        if agent.recv(5)[4:] != bytes([DONE]):
            raise Refused("key")


@contextlib.contextmanager
def _agent(folder: Path, key: bytes, deadline: float) -> Iterator[Path]:
    """An ssh-agent for this call alone: the key is in no file, and the agent ends with the call."""
    path = folder / "agent"
    process = start(["ssh-agent", "-D", "-a", str(path)], folder, ENVIRONMENT)
    try:
        _give_key(process, path, key, deadline)
        yield path
    finally:
        end(process)


def _ssh_command(call: Call, folder: Path, agent: Path) -> str:
    known = folder / "known_hosts"
    known.write_text(f"{call.address.host} {call.host_key}\n")
    options = {
        "HostName": call.ip,
        "HostKeyAlias": call.address.host,
        "UserKnownHostsFile": known,
        "GlobalKnownHostsFile": "/dev/null",
        "StrictHostKeyChecking": "yes",
        "UpdateHostKeys": "no",
        "BatchMode": "yes",
        "PreferredAuthentications": "publickey",
        "IdentityAgent": agent,
        "IdentityFile": "none",
        "ForwardAgent": "no",
        "ProxyCommand": "none",
        "ControlPath": "none",
    }
    parts = ["ssh", "-F", "/dev/null"]
    for name, value in options.items():
        parts += ["-o", f"{name}={value}"]
    return shlex.join(parts)


class Git:
    """Git for one call: where it connects, as whom, and until when."""

    NOT_THERE = ((re.compile(r"[Nn]ot a valid object name|not a tree object|bad object"),
                  "commit_gone"),)  # fmt: skip
    NO_COMMIT = ((re.compile(r"no such commit|malformed object name|bad object|missing"), "loose"),)

    def __init__(self, call: Call, folder: Path, deadline: float, authority: str | None) -> None:
        self.call, self.folder, self.deadline = call, folder, deadline
        self.env = ENVIRONMENT | {
            "HOME": str(folder),
            "GIT_CEILING_DIRECTORIES": str(folder.parent),  # looks for no repository around it
        }
        self.settings = list(SETTINGS)
        if call.ip and not call.address.ssh:
            ip = f"[{call.ip}]" if ":" in call.ip else call.ip
            pinned = f"{call.address.host}:{call.address.port}:{ip}"
            self.settings.append(f"http.curloptResolve={pinned}")
            self.notes = folder / "notes"
            self.env["GIT_TRACE2_EVENT"] = str(self.notes)
        if authority:
            self.settings.append(f"http.sslCAInfo={authority}")

    def run(
        self,
        *args: str,
        said: bytes = b"",
        env: dict[str, str] | None = None,
        over: Callable[[], bool] = lambda: False,
        failures: Sequence[tuple[re.Pattern[str], str]] = (),
        most: int = LARGEST_MESSAGE,
    ) -> bytes:
        """Git's output, or Refused. `said` is its input, which goes through a file; `failures`
        count before FAILURES."""
        process = self._start(args, said, env)
        code, output, errors = finish(process, self.deadline, most, over)
        if code != 0:
            text = QUOTED.sub("", errors.decode(errors="replace"))
            raise Refused(
                next((why for what, why in (*failures, *FAILURES) if what.search(text)), "failed")
            )
        if len(output) > most:
            raise Refused("answer" if most == LARGEST_MESSAGE else "contents")
        return output

    def _start(
        self, args: Sequence[str], said: bytes, env: dict[str, str] | None = None
    ) -> subprocess.Popen[bytes]:
        settings = [part for one in self.settings for part in ("-c", one)]
        # choom: when memory runs out, the kernel ends Git and not the service.
        command = ["choom", "-n", "1000", "--", "git", *settings, *args]
        with tempfile.TemporaryFile(dir=self.folder) as file:
            file.write(said)
            file.seek(0)
            return start(command, self.folder, self.env | (env or {}), file)

    @contextlib.contextmanager
    def stream(self, *args: str, said: bytes) -> Iterator[IO[bytes]]:
        """Git's output to read in parts, for what does not fit in memory. At the deadline Git is
        ended, so the reader comes to an end."""
        process = self._start(args, said)
        assert process.stdout
        late = threading.Event()

        def stop() -> None:
            late.set()
            end(process)

        timer = threading.Timer(max(0.0, self.deadline - time.monotonic()), stop)
        timer.start()
        try:
            yield process.stdout
        except Refused:
            if late.is_set():
                raise Refused("time") from None
            raise
        finally:
            timer.cancel()
            timer.join()
            end(process)
            for one in (process.stdout, process.stderr):
                assert one
                one.close()

    def ask_host(self, *args: str, **how: Any) -> bytes:
        """`run` for a command that talks to the host. Over HTTPS a host may offer Git's old form,
        plain files, and for what comes that way Git leaves out its check of the objects. No
        setting turns that form off, but Git notes the version of the protocol it agreed on, and
        for the old form there is none."""
        try:
            output = self.run(*args, **how)
        except Refused as error:  # what comes in the old form can also end in an error of Git's
            if error.reason == "failed" and self._old_form():
                raise Refused("old_form") from None
            raise
        if self._old_form():
            raise Refused("old_form")
        return output

    def _old_form(self) -> bool:
        """Whether an HTTPS host answered, and not in the modern protocol."""
        if self.call.address.ssh or not self.notes.exists():
            return False
        with self.notes.open(encoding="utf-8", errors="replace") as lines:
            return not any(json.loads(line).get("key") == "negotiated-version" for line in lines)


@contextlib.contextmanager
def git_for(call: Call, deadline: float, authority: str | None) -> Iterator[Git]:
    with tempfile.TemporaryDirectory(prefix="call-", ignore_cleanup_errors=True) as name:
        git = Git(call, Path(name), deadline, authority)
        if not call.address.ssh:
            yield git
            return
        with _agent(git.folder, call.key, deadline) as agent:
            git.env["GIT_SSH_COMMAND"] = _ssh_command(call, git.folder, agent)
            git.env["GIT_SSH_VARIANT"] = "ssh"
            yield git
