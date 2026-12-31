"""restic goes to a client's server beside the agent: the release does not contain it, and its
signed list names the pinned program for each processor."""

import bz2
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from django.core.management import CommandError, call_command

from fleet.agents import tools
from tests.test_agent_release import needs_go

INSTALLER = Path(tools.__file__).parent / "scripts" / "install.sh"
PROGRAM = {"amd64": b"program for amd64", "arm64": b"program for arm64"}


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: Any) -> Path:
    """What the publisher gives, under its own names, with the checksums pinned for it."""
    where, pins = tmp_path / "tools", {}
    where.mkdir()
    for arch, content in PROGRAM.items():
        name, packed = f"restic_{arch}.bz2", bz2.compress(content)
        (where / name).write_bytes(packed)
        pins[("linux", arch)] = (name, hashlib.sha256(packed).hexdigest())
    row = tools.PROGRAMS["restic"]._replace(files=pins)
    monkeypatch.setattr(tools, "PROGRAMS", {"restic": row})
    return where


def made(tmp_path: Path, *args: str) -> Path:
    out = tmp_path / "out"
    call_command("build_agent_dist", "--output", str(out), "--agent-version", "0.4.2", *args)
    return out


@needs_go
def test_the_list_names_the_programs_and_the_release_has_none(tmp_path: Path, folder: Path) -> None:
    out = made(tmp_path, "--tools", str(folder))
    files = json.loads((out / "manifest.json").read_text())["files"]
    assert len(files) == 6
    assert not [file.name for file in out.iterdir() if "restic" in file.name]
    for arch, content in PROGRAM.items():
        assert files[f"restic-linux-{arch}"] == {
            "sha256": hashlib.sha256(content).hexdigest(),
            "size": len(content),
            "version": tools.PROGRAMS["restic"].version,
        }
    # The installer reads digests and the release's version with sed, not a JSON parser.
    line = next(x for x in INSTALLER.read_text().splitlines() if x.strip().startswith("want=$(sed"))
    for name, entry in files.items():
        script = f'name={name}; TMP={out}; {line.strip()}; echo "$want"'
        done = subprocess.run(["sh", "-c", script], capture_output=True, text=True)  # noqa: S603,S607
        assert done.stdout.strip() == entry["sha256"], (name, done.stderr)


def test_a_program_that_is_not_the_pinned_one_stops_the_build(tmp_path: Path, folder: Path) -> None:
    (folder / "restic_arm64.bz2").write_bytes(bz2.compress(b"somebody else's"))
    with pytest.raises(CommandError, match="restic_arm64.bz2 is not"):
        made(tmp_path, "--tools", str(folder))
    (folder / "restic_arm64.bz2").unlink()
    with pytest.raises(CommandError, match="restic_arm64.bz2"):
        made(tmp_path, "--tools", str(folder))
    assert not (tmp_path / "out" / "manifest.json").exists()


def test_the_pins_are_whole() -> None:
    assert set(tools.files()) == {"restic-linux-amd64", "restic-linux-arm64"}
    for file in tools.files().values():
        assert tools.PROGRAMS[file.program].version in file.name
        assert re.fullmatch(r"[0-9a-f]{64}", file.sha256)
