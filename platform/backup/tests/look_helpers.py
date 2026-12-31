"""A made-up restic, kept where SHISO keeps the real one, and a copy that its server called stored.
What the program answers is a file that a test writes; what it was started with is another."""

import hashlib
import json
import platform
import sys
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command

from backup.models import Backup, BackupCopy
from base.accounts.models import User
from fleet.agents import tools

from .backup_helpers import NAME
from .test_destination_test import Server, destination
from .test_send import SNAPSHOT, Sending, backed_up, ready, stored

FOLDER = "/var/lib/shiso-backup/" + NAME

# The program is started with an environment made from nothing, so everything it needs is in it.
PROGRAM = r"""#!@PYTHON@ -IS
import json, os, socket, sys, time
from urllib.parse import urlsplit

SCENARIO, LOG = @PATHS@
args = sys.argv[1:]
with open(LOG, "a") as log:
    log.write(json.dumps({"argv": args, "env": dict(os.environ), "program": sys.argv[0]}) + "\n")
told = json.load(open(SCENARIO))
repo = os.environ.get("RESTIC_REPOSITORY", "")
rest = []
skip = None
for one in args:
    if skip:
        if skip in ("-r", "--repo"):
            repo = one
        skip = None
    elif one in ("-r", "--repo", "-o", "--option"):
        skip = one
    elif one.startswith("--repo="):
        repo = one[7:]
    elif not one.startswith("-"):
        rest.append(one)
answer = next((a for path, a in told.items() if repo.endswith(path)), None)
if answer is None:
    sys.exit(10)
if answer.get("say"):
    words = [answer["say"], os.environ.get("RESTIC_PASSWORD", ""),
             os.environ.get("AWS_SECRET_ACCESS_KEY", "")]
    print(*words)
    print(*words, file=sys.stderr)
time.sleep(answer.get("sleep", 0))
if answer.get("replace"):
    SELF = open(LOG + ".self").read()
    with open(SELF + ".new", "w") as other:
        other.write("#!/bin/sh\necho replaced >> " + LOG + ".replaced\nexit 1\n")
    os.chmod(SELF + ".new", 0o755)
    os.replace(SELF + ".new", SELF)
if answer.get("pull"):
    way = urlsplit(os.environ["HTTPS_PROXY"])
    link = socket.create_connection((way.hostname, way.port), 10)
    link.sendall(b"CONNECT s3.example.com:443 HTTP/1.1\r\n\r\n")
    head = b""
    while not head.endswith(b"\r\n\r\n"):
        one = link.recv(1)
        if not one:
            sys.exit(1)
        head += one
    got = 0
    try:
        while data := link.recv(65536):
            got += len(data)
    except OSError:
        pass
    if got < answer["pull"]:
        sys.exit(1)
if answer.get("exit"):
    sys.exit(answer["exit"])
if rest[:1] == ["snapshots"]:
    print(answer.get("raw") or json.dumps(answer.get("snapshots", [])))
elif rest[:1] == ["dump"]:
    held = [s for s in answer.get("snapshots", []) if s["id"] == rest[1]]
    if answer.get("no_dump") or not held or rest[2] != held[0]["paths"][0] + "/manifest.json":
        sys.exit(1)
    sys.stdout.write(answer["manifest"] + "x" * answer.get("padding", 0))
else:
    sys.exit(1)
"""

MANIFEST = '{"made": "up"}'


def sum_of(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def snapshot(env: int, **other: Any) -> dict[str, Any]:
    return {
        "id": SNAPSHOT, "short_id": SNAPSHOT[:8], "hostname": f"e{env}", "tags": [NAME],
        "paths": [FOLDER],
    } | other  # fmt: skip


@dataclass
class Restic:
    path: Path
    scenario: Path
    log: Path

    def holds(self, store: str, env: int, **answer: Any) -> None:
        """What the store at this path answers: by default the backup as it was sent."""
        told = json.loads(self.scenario.read_text())
        told[store] = {"snapshots": [snapshot(env)], "manifest": MANIFEST} | answer
        self.scenario.write_text(json.dumps(told))

    def forget(self) -> None:
        self.scenario.write_text("{}")

    def runs(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]


@pytest.fixture
def restic(tmp_path: Path, settings: Any) -> Restic:
    settings.MEDIA_ROOT = str(tmp_path / "filestore")
    settings.SHISO_AGENT_DIST_DIR = tmp_path / "dist"
    (tmp_path / "dist").mkdir()
    tools.folder().mkdir(parents=True)
    scenario, log = tmp_path / "scenario.json", tmp_path / "restic.log"
    scenario.write_text("{}")
    paths = json.dumps([str(scenario), str(log)])
    content = PROGRAM.replace("@PYTHON@", sys.executable).replace("@PATHS@", paths).encode()
    kept = tools.folder() / hashlib.sha256(content).hexdigest()
    kept.write_bytes(content)
    kept.chmod(tools.MODE)
    log.with_name(log.name + ".self").write_text(str(kept))  # its own name is its sum
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    name = f"restic-linux-{arch}"
    entry = {"sha256": kept.name, "size": len(content), "version": "0.20.0"}
    (tmp_path / "dist" / "manifest.json").write_text(json.dumps({"files": {name: entry}}))
    return Restic(kept, scenario, log)


@dataclass
class Sent:
    """One copy that its server called stored, on S3 storage, and SHISO has not looked yet."""

    server: Server
    copy_id: int
    store: str
    env: int
    operation: Any
    admin: User

    @property
    def copy(self) -> BackupCopy:
        return BackupCopy.objects.get(pk=self.copy_id)

    @property
    def backup(self) -> Backup:
        return Backup.objects.get(pk=self.copy.backup_id)


def send_one(admin: User, server: Server, **where: Any) -> Sent:
    destination(server.env.client, **where)
    backup = backed_up(admin, server)
    Backup.objects.filter(pk=backup.pk).update(manifest_sha256=sum_of(MANIFEST))
    ready()
    copy = BackupCopy.objects.get(backup=backup)
    sending = Sending(copy)
    sending.ends(stored())
    sending.operation.refresh_from_db()  # as it ended, for a test that saves it again
    assert sending.operation.state == "succeeded"
    return Sent(
        server, copy.pk, sending.task.args["store"], server.env.pk, sending.operation, admin
    )


@pytest.fixture
def sent(admin: User, server: Server, restic: Restic) -> Sent:
    return send_one(admin, server)


def look() -> str:
    """One run of the command; what it printed."""
    out, err = StringIO(), StringIO()
    call_command("look_at_copies", stdout=out, stderr=err)
    return out.getvalue() + err.getvalue()


def again(model: Any, of: Any, **changes: Any) -> Any:
    """A second row like this one."""
    row = model.objects.get(pk=of.pk)
    row.pk = None
    row._state.adding = True
    for name, value in changes.items():
        setattr(row, name, value)
    row.save()
    return row
