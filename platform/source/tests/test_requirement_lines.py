"""What SHISO makes of the lines of a requirements.txt and of a manifest."""

from pathlib import Path
from typing import Any

import pytest

from source.git_service.contents import Reader


@pytest.fixture
def read(tmp_path: Path) -> Any:
    with Reader(tmp_path, float("inf")) as reader:
        yield lambda text: reader.read("requirements", text.encode())["lines"]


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
            assert reader.read("requirements", text.encode())["lines"][0][4] == ["bad"]


def test_a_manifest_gives_plain_names(tmp_path: Path) -> None:
    manifest = b"""# -*- coding: utf-8 -*-
{'name': 'X', 'version': '18.0.1.0.0', 'depends': ['base', 'web'], 'license': 'AGPL-3',
 'external_dependencies': {'python': ['zeep', 'xlrd>=1'], 'bin': ['wkhtmltopdf']}}"""
    with Reader(tmp_path, float("inf")) as reader:
        assert reader.read("manifest", manifest) == {
            "version": "18.0.1.0.0", "licence": "AGPL-3", "depends": ["base", "web"],
            "python": ["zeep", "xlrd>=1"], "system": ["wkhtmltopdf"],
        }  # fmt: skip
        assert reader.read("manifest", b"{}")["depends"] == []
