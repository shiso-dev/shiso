"""The program that reads manifests and requirements.txt, and what it makes of them. In a file of
its own: ending that program also ends every other child of the process, such as a service."""

import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest

from source.git_service import contents, processes
from source.git_service.contents import Reader
from source.git_service.rules import Call
from source.tests.test_git_service import MARK, MB
from source.tests.test_reading_hostile_commits import GOOD, link, module, plant


def said(reader: Reader, kind: str, data: bytes) -> dict[str, Any]:
    found = reader.read(kind, data)
    assert found is not None
    return found


@pytest.fixture
def read(tmp_path: Path) -> Any:
    with Reader(tmp_path, float("inf")) as reader:
        yield lambda text: said(reader, "requirements", text.encode())["lines"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("phonenumbers==8.13.1", ("phonenumbers", "==8.13.1", "", [])),
        ("phonenumbers == 8.13.1  # for contacts", ("phonenumbers", "== 8.13.1", "", [])),
        ("zeep===4.2", ("zeep", "===4.2", "", [])),
        ("xlrd[xls]==1.2 ; python_version < '3.12'",
         ("xlrd", "==1.2", "python_version < '3.12'", [])),
        ("xlrd==1.2 --hash=sha256:" + "a" * 64, ("xlrd", "==1.2", "", [])),
        ("xlrd (==1.2)", ("xlrd", "==1.2", "", [])),
        ("xlrd", ("xlrd", "", "", ["unpinned"])),
        ("xlrd>=1.2,<2", ("xlrd", ">=1.2,<2", "", ["unpinned"])),
        ("xlrd==1.*", ("xlrd", "==1.*", "", ["unpinned"])),
        ("xlrd~=1.2", ("xlrd", "~=1.2", "", ["unpinned"])),
        ("xlrd @ https://u:word@git.test/x.whl", ("xlrd", "", "", ["address"])),
        ("https://u:word@git.test/x.whl", ("", "", "", ["address"])),
        ("git+https://word@git.test/x.git@main#egg=x", ("", "", "", ["address"])),
        ("-e git+https://word@git.test/x.git#egg=x", ("", "", "", ["editable"])),
        ("--editable ./word", ("", "", "", ["editable"])),
        ("./word/x.whl", ("", "", "", ["path"])),
        ("/word/x", ("", "", "", ["path"])),
        ("file:///word", ("", "", "", ["path"])),
        ("x-1.0-py3-none-any.whl", ("", "", "", ["path"])),
        ("-r word.txt", ("", "", "", ["other_file"])),
        ("-c word.txt", ("", "", "", ["other_file"])),
        ("--requirement=word.txt", ("", "", "", ["other_file"])),
        ("--index-url https://u:word@pypi.test", ("", "", "", ["index"])),
        ("-i https://pypi.test", ("", "", "", ["index"])),
        ("--extra-index-url=https://u:word@pypi.test", ("", "", "", ["index"])),
        ("--find-links https://word", ("", "", "", ["index"])),
        ("-f https://word", ("", "", "", ["index"])),
        ("--no-index", ("", "", "", ["index"])),
        ("--pre", ("", "", "", ["bad"])),
        ("two words", ("", "", "", ["bad"])),
        ("x==", ("", "", "", ["bad"])),
        ("x=1", ("", "", "", ["bad"])),
        ("x==1;", ("", "", "", ["bad"])),
        ("$(id)", ("", "", "", ["bad"])),
        ("x" * 5000, ("", "", "", ["bad"])),
    ],
)  # fmt: skip
def test_each_kind_of_line(read: Any, line: str, expected: Any) -> None:
    ((number, *found),) = read(line)
    assert (number, tuple(found)) == (1, expected)
    assert "word@" not in repr(found) and "word" not in repr(found[:2])


def test_a_line_is_counted_where_it_begins(read: Any) -> None:
    text = "# ours\n\nxlrd==1 \\\n  --hash=sha256:aa\r\nzeep==2\n   \n# x \\\nlxml==3\n"
    assert [(one[0], one[1]) for one in read(text)] == [(3, "xlrd"), (5, "zeep"), (8, "lxml")]


def test_a_line_that_a_slow_pattern_would_choke_on_takes_no_time(tmp_path: Path) -> None:
    with Reader(tmp_path, float("inf")) as reader:
        for text in ("a" + " " * 500_000 + "!", "a[" + "a," * 200_000, "x" + "==1," * 200_000):
            assert said(reader, "requirements", text.encode())["lines"][0][4] == ["bad"]


def test_a_manifest_gives_plain_names(tmp_path: Path) -> None:
    manifest = b"""# -*- coding: utf-8 -*-
{'name': 'X', 'version': '18.0.1.0.0', 'depends': ['base', 'web'], 'license': 'AGPL-3',
 'external_dependencies': {'python': ['zeep', 'xlrd>=1'], 'bin': ['wkhtmltopdf']}}"""
    with Reader(tmp_path, float("inf")) as reader:
        assert reader.read("manifest", manifest) == {
            "version": "18.0.1.0.0", "licence": "AGPL-3", "depends": ["base", "web"],
            "python": ["zeep", "xlrd>=1"], "system": ["wkhtmltopdf"],
        }  # fmt: skip
        assert said(reader, "manifest", b"{}")["depends"] == []


def test_the_reader_has_a_limit_for_memory_and_for_time(tmp_path: Path) -> None:
    with contents.Reader(tmp_path, float("inf")) as reader:
        assert reader.read("manifest", b"[" + b"1," * 3_000_000 + b"]") is None
        first = reader.process
        assert said(reader, "manifest", GOOD)["version"] == "18.0.1.0.0"
        assert reader.process is not first
        assert reader.process is not None
        limits = Path(f"/proc/{reader.process.pid}/limits").read_text()
        (memory,) = [line for line in limits.splitlines() if "address space" in line]
        assert int(memory.split()[3]) <= 256 * MB


def test_one_reader_reads_all_manifests_of_a_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started = []
    real = processes.start

    def spy(*args: Any) -> Any:
        started.append(args)
        return real(*args)

    monkeypatch.setattr(contents, "start", spy)
    with contents.Reader(tmp_path, float("inf")) as reader:
        for _ in range(50):
            assert reader.read("manifest", GOOD)
    assert len(started) == 1


def test_no_file_of_the_repository_is_written_anywhere(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Run in this process, so that every file that Python opens for writing can be seen."""
    store = tmp_path / "store"
    copy = store / "7.git"
    subprocess.run(["git", "init", "-q", "--bare", str(copy)], check=True)
    (copy / "mark").write_text(MARK)
    rest = tmp_path / "rest"
    rest.mkdir()
    commit = plant(
        copy,
        {
            "m": module(b"{'name': 'word-of-the-repository'}", **{"requirements.txt": b"word==1"}),
            "l": link("m"),
        },
    )
    written: list[bytes] = []
    real = tempfile.TemporaryFile

    def spy(*args: Any, **kwargs: Any) -> Any:
        file = real(*args, **kwargs)
        write = file.write

        def keep(data: bytes) -> Any:
            written.append(bytes(data))
            return write(data)

        return _Spy(file, keep)

    monkeypatch.setattr(tempfile, "TemporaryFile", spy)
    monkeypatch.setattr(tempfile, "tempdir", str(rest))
    before = {p for p in copy.rglob("*") if p.is_file()}
    call = Call(7, 60, mark=MARK, commit=commit, largest=MB)
    found = contents.read(call, store, None)
    assert [one["folder"] for one in found["modules"]] == ["m"]
    assert not any(b"word" in data for data in written)
    assert list(rest.rglob("*")) == []
    after = {p for p in copy.rglob("*") if p.is_file()}
    assert after <= before
    assert not any(b"word" in p.read_bytes() for p in after)


class _Spy:
    def __init__(self, file: Any, write: Any) -> None:
        self.file, self.write = file, write

    def __getattr__(self, name: str) -> Any:
        return getattr(self.file, name)

    def __enter__(self) -> Any:
        self.file.__enter__()
        return self

    def __exit__(self, *args: Any) -> None:
        self.file.__exit__(*args)
