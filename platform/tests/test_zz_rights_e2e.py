"""Scratch: record today's answers about rights, then take them again and compare."""

import time
from pathlib import Path

import pytest

from base.tests.authority_helpers import world as world  # noqa: F401
from tests import access_world

OUT = Path(__file__).resolve().parents[2] / "junit" / "pictures"


@pytest.mark.parametrize("write", [True, False], ids=["record", "again"])
@pytest.mark.parametrize("group", ["people", "inventory", "operations", "places"])
@pytest.mark.django_db
def test_rights(world, tmp_path, monkeypatch, group, write):  # noqa: F811
    OUT.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(access_world, "DATA", OUT)
    monkeypatch.setattr(access_world, "WRITE_ANSWERS", write)
    start = time.monotonic()
    try:
        access_world.compare(group, world, tmp_path)
    finally:
        for file in tmp_path.glob("time_*.txt"):
            (OUT / f"{file.stem}-{write}.txt").write_text(file.read_text("utf-8"), "utf-8")
        with (OUT / "seconds.txt").open("a", encoding="utf-8") as file:
            file.write(f"{group} write={write} {time.monotonic() - start:.1f}\n")
