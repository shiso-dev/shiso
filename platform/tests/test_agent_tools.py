"""The programs that go to a client's server beside the agent: only the pinned archives, in the
same signed list, and only when they are asked for."""

import bz2
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from rest_framework.test import APIClient

from fleet.agents.management.commands import build_agent_dist as build
from tests.test_agent_release import needs_go

INSTALLER = Path(build.__file__).parents[2] / "scripts" / "install.sh"
PROGRAM = {"amd64": b"program for amd64", "arm64": b"program for arm64"}
PROGRAM_NAMES = [f"restic-linux-{arch}" for arch in PROGRAM]


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: Any) -> Path:
    """What the publisher gives, under its own names, with the checksums pinned for it."""
    where, pins = tmp_path / "tools", {}
    where.mkdir()
    for arch, content in PROGRAM.items():
        name, packed = f"restic_{arch}.bz2", bz2.compress(content)
        (where / name).write_bytes(packed)
        pins[f"restic-linux-{arch}"] = (name, hashlib.sha256(packed).hexdigest())
    monkeypatch.setattr(build, "TOOLS", pins)
    return where


def made(tmp_path: Path, *args: str) -> Path:
    out = tmp_path / "out"
    call_command("build_agent_dist", "--output", str(out), "--agent-version", "0.4.2", *args)
    return out


@needs_go
@pytest.mark.django_db
def test_the_list_names_the_programs_and_the_installer_still_finds_its_own(
    tmp_path: Path, folder: Path, settings: Any
) -> None:
    out = made(tmp_path, "--tools", str(folder))
    files = json.loads((out / "manifest.json").read_text())["files"]
    assert len(files) == 6
    for arch, content in PROGRAM.items():
        name = f"restic-linux-{arch}"
        assert (out / name).read_bytes() == content
        wanted = {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
        assert files[name] == wanted
    settings.SHISO_AGENT_DIST_DIR = str(out)
    for name in PROGRAM_NAMES:
        served = APIClient().get(f"/agent/v1/dist/{name}")
        assert b"".join(served.streaming_content) == (out / name).read_bytes()  # type: ignore[attr-defined]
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


@needs_go
def test_a_build_without_them_leaves_none_of_an_earlier_one(tmp_path: Path, folder: Path) -> None:
    made(tmp_path, "--tools", str(folder))
    out = made(tmp_path)
    assert not [file.name for file in out.iterdir() if file.name.startswith("restic")]


def test_the_pins_are_whole() -> None:
    assert set(build.TOOLS) == {"restic-linux-amd64", "restic-linux-arm64"}
    assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for _, digest in build.TOOLS.values())
