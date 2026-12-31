"""Commits that were made to harm: the Git service reads them from a copy where they were planted
object by object, because Git itself refuses to make some of them."""

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from source import git_client
from source.git_client import Contents, GitServiceError, Remote
from source.git_service import contents
from source.git_service.rules import Refused
from source.tests.git_host import git
from source.tests.test_git_service import (  # noqa: F401
    MARK,
    MB,
    fetch,
    host,
    number,
    post,
    remote,
    repository,
    service,
)

Tree = dict[str, Any]
GOOD = b"{'name': 'Good', 'version': '18.0.1.0.0', 'depends': ['base']}"
COMMIT = "c" * 40
LFS = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"a" * 64 + b"\nsize 12345\n"


def link(target: str) -> tuple[str, bytes]:
    return "120000", target.encode()


def submodule(commit: str = COMMIT) -> tuple[str, str]:
    return "160000", commit


def module(manifest: bytes = GOOD, **more: Any) -> Tree:
    return {"__init__.py": b"", "__manifest__.py": manifest, **more}


def gitmodules(**places: str) -> bytes:
    """By folder (`__` is a slash) the address."""
    text = ""
    for folder, address in places.items():
        path = folder.replace("__", "/")
        text += f'[submodule "{path}"]\n\tpath = {path}\n\turl = {address}\n'
    return text.encode()


def _run(copy: Path, *args: str, said: bytes = b"") -> str:
    done = subprocess.run(
        ["git", f"--git-dir={copy}", *args], input=said, capture_output=True, check=True
    )
    return done.stdout.decode().strip()


def _tree(copy: Path, tree: Tree) -> str:
    lines = b""
    for name, value in tree.items():
        if isinstance(value, dict):
            mode, kind, blob = "40000", "tree", _tree(copy, value)
        elif isinstance(value, bytes):
            mode, kind = "100644", "blob"
            blob = _run(copy, "hash-object", "-w", "--stdin", said=value)
        elif value[0] == "160000":
            mode, kind, blob = value[0], "commit", value[1]
        else:
            mode, kind = value[0], "blob"
            blob = _run(copy, "hash-object", "-w", "--stdin", said=value[1])
        lines += f"{mode} {kind} {blob}\t".encode() + os.fsencode(name) + b"\0"
    return _run(copy, "mktree", "-z", "--missing", said=lines)


def plant(copy: Path, tree: Tree) -> str:
    who = ("-c", "user.name=T", "-c", "user.email=t@example.com")
    return _run(copy, *who, "commit-tree", "-m", "Planted", _tree(copy, tree))


class Reading:
    def __init__(self, running: Any, pk: int) -> None:
        self.service, self.number = running, pk
        self.copy = Path(running.store) / f"{pk}.git"

    def __call__(self, tree: Tree, largest: int = MB, **how: Any) -> Contents:
        commit = plant(self.copy, tree)
        return git_client.read(
            self.service.url, self.number, MARK, commit, largest, how.pop("seconds", 60), **how
        )


@pytest.fixture
def read(service: Any, remote: Remote, number: int) -> Reading:  # noqa: F811
    fetch(service.url, number, remote, ["main"], 20, 100 * MB)
    return Reading(service, number)


def kinds(found: Contents) -> dict[str, str]:
    return {one.file: one.kind for one in found.problems}


# --- manifests are data, never code ---


@pytest.mark.parametrize(
    "manifest",
    [
        b"__import__('os').system('touch %s')",
        b"{'name': __import__('os').system('touch %s')}",
        b"{'name': open('%s', 'w')}",
        b"import os\n{'name': 'x'}",
        b"[x for x in ().__class__.__bases__]",
        b"{'name': 'a' + 'b'}",
        b"['a', 'list']",
        b"{'depends': 'base'}",
        b"{'depends': [1]}",
        b"{'version': 18.0}",
        b"{'external_dependencies': ['x']}",
        b"{",
        b"",
        b"\xff\xfe",
        b"{'name': '\x00'}",
    ],
)
def test_a_manifest_that_is_not_plain_data_is_a_problem_and_never_runs(
    read: Reading, tmp_path: Path, manifest: bytes
) -> None:
    sign = tmp_path / "ran"
    manifest = manifest.replace(b"%s", str(sign).encode())
    found = read({"bad": module(manifest), "good": module()})
    assert not sign.exists()
    assert kinds(found) == {"bad/__manifest__.py": "manifest"}
    assert [one.folder for one in found.modules] == ["bad", "good"]
    assert found.modules[1].version == "18.0.1.0.0"


@pytest.mark.parametrize(
    "manifest",
    [
        b"-" * 900_000 + b"1",  # the stack of the C parser
        b"{'a': " * 90 + b"1" + b"}" * 90 + b"." + b"a." * 400_000 + b"a",
        b"[" + b"1," * 450_000 + b"]",  # memory: some hundred times its size
        b"{" + b"'a':(1,2,3)," * 80_000 + b"}",
    ],
    ids=["stack", "nested", "list", "dictionary"],
)
def test_a_manifest_that_eats_the_reader_ends_the_reader_and_not_the_service(
    read: Reading,
    manifest: bytes,
) -> None:
    tree = {"a": module(), "b": module(manifest), "c": module(), "d": module(manifest)}
    found = read(tree)
    assert set(kinds(found)) == {"b/__manifest__.py", "d/__manifest__.py"}
    assert set(kinds(found).values()) <= {"manifest", "manifest_ended"}
    assert {one.folder: one.version for one in found.modules}["c"] == "18.0.1.0.0"
    assert read({"x": module()}).problems == []  # the service goes on


def test_a_manifest_over_the_limit_is_not_read(read: Reading) -> None:
    found = read({"big": module(GOOD + b"#" * 5000), "good": module()}, largest=4096)
    assert kinds(found) == {"big/__manifest__.py": "manifest_large"}


# --- links ---


@pytest.mark.parametrize(
    "tree",
    [
        {"x": link("/etc/passwd")},
        {"x": link("..")},
        {"x": link("../other")},
        {"a": {"b": {"x": link("../../../other")}}},
        {"a": {"b": {"up": link("../..")}}, "x": link("a/b/up/../other")},
        {"a": {"up": link("..")}, "x": link("a/up/../other")},
        {"x": link("missing/../../other")},
        {"x": link("x")},
        {"x": link("y"), "y": link("x")},
        {"x": link("a" * 5000)},
        {"x": link("")},
        {"x": link("oca/web/../../../other"), "oca": {"web": submodule()}},
        {"x": link("oca/web/deep/../a"), "oca": {"web": submodule()}},
    ],
)
def test_a_link_that_leaves_the_repository_is_named(read: Reading, tree: Tree) -> None:
    found = read({"good": module(), **tree})
    named = {path for path, kind in kinds(found).items() if kind == "link"}
    assert "x" in {path.rpartition("/")[2] for path in named}


def test_a_link_that_stays_inside_is_no_problem_and_leads_to_its_modules(read: Reading) -> None:
    found = read(
        {
            ".repos": {"web": {"web_x": module()}},
            "addons": {"web_x": link("../.repos/web/web_x"), "nothing": link("../gone")},
            "more": link(".repos/web"),
        }
    )
    assert found.problems == []
    assert [one.folder for one in found.modules] == [".repos/web/web_x"]
    assert {(one.path, one.submodule, one.to) for one in found.links} == {
        ("addons/web_x", "", ".repos/web/web_x"),
        ("more", "", ".repos/web"),
    }


# --- submodules ---


@pytest.mark.parametrize(
    "path",
    ["../x", "a/../x", "/x", ".git", "a/.git", ".GIT/x", "x\r", "x\n", "a//x", "", " x"],
    ids=[f"path{n}" for n in range(11)],
)
def test_the_path_of_a_submodule_is_a_plain_folder(read: Reading, path: str) -> None:
    quoted = path.replace("\r", "\r").replace("\n", "\\n")
    text = f'[submodule "s"]\n\tpath = "{quoted}"\n\turl = https://git.test/web.git\n'
    found = read({"good": module(), ".gitmodules": text.encode()})
    assert set(kinds(found).values()) == {"submodule_path"}
    assert found.submodules == []


@pytest.mark.parametrize(
    "name", [".git", "..", "x\r", "x\u202ey", "\udcff"], ids=["git", "up", "cr", "turn", "byte"]
)
def test_a_submodule_that_stands_at_such_a_path_is_refused_too(read: Reading, name: str) -> None:
    found = read({"good": module(), name: submodule()})
    assert set(kinds(found).values()) == {"submodule_path"}
    assert found.submodules == []


@pytest.mark.parametrize(
    "address",
    [
        "https://user:secret-word@git.test/web.git",
        "https://secret-word@git.test/web.git",
        "file:///secret-word",
        "ext::sh -c secret-word",
        "/secret-word",
        "-uhttps://git.test/secret-word",
        "../\u202esecret-word",
    ],
)
def test_an_address_that_shiso_does_not_take_is_named_and_not_repeated(
    read: Reading, address: str
) -> None:
    text = gitmodules(web=address)
    found = read({"web": submodule(), ".gitmodules": text})
    assert kinds(found) == {"web": "submodule_address"}
    assert "secret-word" not in repr(found)


def test_a_submodule_without_an_address_and_one_with_two_are_problems(read: Reading) -> None:
    twice = b'[submodule "b"]\n\tpath = two\n\turl = https://git.test/b.git\n'
    text = gitmodules(two="https://git.test/a.git") + twice
    found = read({"one": submodule(), "two": submodule(), ".gitmodules": text})
    assert kinds(found) == {"one": "submodule_address", "two": "submodule_address"}


def test_a_list_of_submodules_reads_no_other_file(read: Reading, tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_bytes(gitmodules(web="https://git.test/stolen.git"))
    text = f"[include]\n\tpath = {secret}\n".encode()
    found = read({"web": submodule(), ".gitmodules": text})
    assert kinds(found) == {"web": "submodule_address"}
    found = read({"web": submodule(), ".gitmodules": link(str(secret))})
    assert "submodule_address" in kinds(found).values() and found.submodules == []


LONG = ["s/" + "\u00e9" * 480 + f"{i}" for i in range(9000)]


def test_folders_with_letters_outside_ascii_are_asked_for(read: Reading) -> None:
    assert [one.folder for one in read({"m": module()}, folders=tuple(LONG[:4000])).modules]


def test_a_question_too_large_for_the_service_is_not_sent() -> None:
    with pytest.raises(GitServiceError) as error:
        git_client.read("http://nowhere.invalid", 1, MARK, COMMIT, MB, 5, folders=tuple(LONG))
    assert error.value.reason == "contents"


# --- what a commit may not hold ---


def test_what_is_no_file_program_link_or_submodule_is_a_problem(read: Reading) -> None:
    found = read({"good": module(), "odd": ("140000", b"x")})
    assert list(kinds(found)) == ["odd"]


def test_a_large_file_that_is_only_a_pointer_is_named(read: Reading) -> None:
    found = read({"m": module(static={"film.mp4": LFS, "b.mp4": LFS}), "docs": {"a.mp4": LFS}})
    (problem,) = found.problems
    assert (problem.kind, problem.file, problem.count) == ("lfs", "m/static", 2)


@pytest.mark.parametrize(
    "tree",
    [
        {"m": module(**{"x.pyc": b"x"})},
        {"m": module(__pycache__={"x.cpython-312.pyc": b"x"})},
        {"m": module(__pycache__={"notes.txt": b"x"})},
        {"m": module(models={"__pycache__": link("../../other")}), "other": {"a.txt": b"x"}},
        {"m": module(lib=link("../shared")), "shared": {"x.pyc": b"x"}},
        {"m": module(lib=link("../one")), "one": {"l": link("../two")}, "two": {"x.pyc": b"x"}},
    ],
)
def test_compiled_python_in_a_module_is_named(read: Reading, tree: Tree) -> None:
    assert [one.kind for one in read(tree).problems] == ["compiled"]


def test_compiled_python_that_no_module_reaches_is_no_problem(read: Reading) -> None:
    tree = {"m": module(), "scripts": {"x.pyc": b"x"}}
    assert read(tree).problems == []
    (problem,) = read(tree, folders=("scripts",)).problems  # another repository's module links here
    assert (problem.kind, problem.file) == ("compiled", "scripts/x.pyc")


@pytest.mark.parametrize(
    "name", ["a\nb", "a\u202eb", "\udcff", "a\x07"], ids=["line", "turn", "byte", "bell"]
)
def test_a_module_whose_name_cannot_be_shown_is_a_problem(read: Reading, name: str) -> None:
    found = read({name: module(), "good": module()})
    assert [one.kind for one in found.problems] == ["name"]
    assert [one.folder for one in found.modules] == ["good"]


# --- sizes, and what reaches the disk ---


def test_a_tree_that_unfolds_without_end_ends_the_call(read: Reading) -> None:
    tree: Tree = {str(n): b"x" for n in range(10)}
    top = _tree(read.copy, tree)
    for _ in range(12):
        lines = "".join(f"40000 tree {top}\t{n}\0" for n in range(10))
        top = _run(read.copy, "mktree", "-z", said=lines.encode())
    who = ("-c", "user.name=T", "-c", "user.email=t@example.com")
    commit = _run(read.copy, *who, "commit-tree", "-m", "Bomb", top)
    with pytest.raises(GitServiceError) as error:
        git_client.read(read.service.url, read.number, MARK, commit, MB, 5)
    assert error.value.reason in ("time", "contents")
    assert read({"x": module()}).problems == []


def test_more_modules_than_a_commit_may_hold_end_the_call(
    read: Reading, monkeypatch: pytest.MonkeyPatch
) -> None:
    from source.git_service.tree import Tree as Listed

    monkeypatch.setattr(contents, "MOST_MODULES", 2)
    listing = b"".join(
        b"100644 blob " + b"a" * 40 + b" 1\t" + f"m{n}/{name}".encode() + b"\0"
        for n in range(3)
        for name in ("__init__.py", "__manifest__.py")
    )
    with pytest.raises(Refused, match="contents"):
        contents.modules_of(Listed(listing))


# --- only what stands on a branch or a tag ---


def test_a_commit_counts_only_on_a_branch_or_a_tag(
    service: Any,  # noqa: F811
    remote: Remote,  # noqa: F811
    repository: Path,  # noqa: F811
    number: int,  # noqa: F811
) -> None:
    work = repository.with_suffix(".work")

    def commit(name: str) -> str:
        (work / name).write_text(name)
        git("add", "--", name, folder=work)
        git("commit", "-q", "-m", name, folder=work)
        return git("rev-parse", "HEAD", folder=work)

    def ask(which: str) -> Contents:
        return git_client.read(service.url, number, MARK, which, MB, 20, on_branch=True)

    first = commit("one")
    git("push", "-q", "origin", "HEAD:refs/heads/main", folder=work)
    lost = commit("two")
    git("push", "-q", "origin", "HEAD:refs/heads/main", folder=work)
    fetch(service.url, number, remote, ["main"], 20, 100 * MB)
    assert ask(lost) and ask(first)  # also one that is not the newest

    git("reset", "-q", "--hard", first, folder=work)
    git("push", "-q", "-f", "origin", "HEAD:refs/heads/main", folder=work)
    pull = commit("three")
    git("push", "-q", "origin", "HEAD:refs/pull/1/head", folder=work)
    fetch(service.url, number, remote, ["main"], 20, 100 * MB)
    for which in (lost, pull, "d" * 40):  # still in the copy, never there, unknown
        with pytest.raises(GitServiceError) as error:
            ask(which)
        assert error.value.reason == "loose"
    git("tag", "v1", lost, folder=work)
    git("push", "-q", "origin", "v1", folder=work)
    fetch(service.url, number, remote, ["main"], 20, 100 * MB, tags=("v1",))
    assert ask(lost)


# --- the call and its answer ---


@pytest.mark.parametrize(
    "changes",
    [
        {"commit": "main"}, {"commit": "HEAD"}, {"commit": "a" * 39}, {"commit": None},
        {"commit": "--all"}, {"largest": 0}, {"largest": "1"}, {"on_branch": 1},
        {"folders": ["../x"]}, {"folders": "x"}, {"mark": None},
    ],
)  # fmt: skip
def test_the_service_takes_only_the_number_of_a_commit(service: Any, changes: Any) -> None:  # noqa: F811
    import json

    plain = {
        "repository": 1, "mark": MARK, "commit": COMMIT, "largest": MB, "on_branch": False,
        "folders": [], "seconds": 5,
    }  # fmt: skip
    status, answer = post(service, "/read", json.dumps(plain | changes).encode())
    assert (status, answer) == (400, {"error": "call"})


def test_a_commit_that_is_not_in_the_copy_says_so(read: Reading) -> None:
    with pytest.raises(GitServiceError) as error:
        git_client.read(read.service.url, read.number, MARK, "d" * 40, MB, 5)
    assert error.value.reason == "commit_gone"


PLAIN: dict[str, Any] = {
    "modules": [
        {
            "folder": "m", "manifest": "__manifest__.py", "version": "1", "licence": "",
            "depends": ["base"], "python": [], "system": [],
        }
    ],
    "links": [{"path": "l", "submodule": "", "to": "m", "inside": False}],
    "submodules": [{"path": "s", "address": "https://git.test:443/a.git", "commit": COMMIT}],
    "requirements": [
        {"file": "requirements.txt", "line": 1, "name": "x", "rule": "==1", "condition": "",
         "marks": []}
    ],
    "problems": [{"kind": "lfs", "file": "m/a", "module": "m", "count": 1, "line": 0}],
    "used": [1, 4096, 70, 0, 0, 90],
}  # fmt: skip


def _changed(part: str, **changes: Any) -> dict[str, Any]:
    return PLAIN | {part: [PLAIN[part][0] | changes]}


@pytest.mark.parametrize(
    "answer",
    [
        _changed("modules", folder="../m"),
        _changed("modules", version="a\u202eb"),
        _changed("modules", version="x" * 201),
        _changed("modules", depends="base"),
        _changed("modules", manifest="setup.py"),
        _changed("modules", more=1),
        _changed("links", path="/etc"),
        _changed("links", to="../x"),
        _changed("links", inside="yes"),
        _changed("submodules", path=".git"),
        _changed("submodules", address="file:///etc"),
        _changed("submodules", commit="main"),
        _changed("requirements", line=-1),
        _changed("requirements", name="a b"),
        _changed("requirements", marks=["other"]),
        _changed("problems", kind="other"),
        _changed("problems", file="a\nb"),
        _changed("problems", count=0),
        PLAIN | {"modules": {}},
        PLAIN | {"more": []},
        {},
    ],
)
def test_the_client_passes_on_nothing_it_does_not_know(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    import json

    said = {"body": PLAIN}
    monkeypatch.setattr(
        git_client, "_post", lambda *_: (200, json.dumps(said["body"], default=str).encode())
    )
    ask = ("http://git", 1, MARK, COMMIT, MB, 5)
    assert git_client.read(*ask).modules[0].folder == "m"
    said["body"] = answer
    with pytest.raises(GitServiceError) as error:
        git_client.read(*ask)
    assert error.value.reason == "misfit"  # it came, so it says something about the commit


def test_a_link_to_a_folder_that_holds_only_links_is_told_too(read: Reading) -> None:
    found = read(
        {
            ".repos": {"web_x": module()},
            ".addons": {"web_x": link("../.repos/web_x")},
            "addons": link(".addons"),
            "docs": link("text"),
            "text": {"a": b"a"},
        }
    )
    assert [(one.path, one.to) for one in found.links] == [
        (".addons/web_x", ".repos/web_x"),
        ("addons", ".addons"),
    ]


def test_a_link_to_a_module_inside_a_module_is_named(read: Reading) -> None:
    inner = {**module(), "x.pyc": b"x"}
    found = read(
        {
            ".old": {"outer": {**module(), "x": inner, "README.md": b"a"}},
            "addons": {"x": link("../.old/outer/x")},
            "docs": link(".old/outer/README.md"),  # leads to no module
        }
    )
    assert kinds(found) == {"addons/x": "link_nested", ".old/outer/x/x.pyc": "compiled"}


def test_links_to_folders_of_links_are_told_however_many_there_are(read: Reading) -> None:
    tree: Tree = {".f0": {"m": module()}}
    for at in range(1, 6):
        tree[f".f{at}"] = {"n": link(f"../.f{at - 1}")}
    found = read({**tree, "addons": link(".f5"), "addons.txt": b"a"})
    assert [one.path for one in found.links] == [*(f".f{at}/n" for at in range(1, 6)), "addons"]


def test_requirements_beside_links_are_read(read: Reading) -> None:
    addons = {"web_x": link("../.repos/web_x"), "requirements.txt": b"xlrd==1.2"}
    found = read({".repos": {"web_x": module()}, "addons": addons})
    assert [one.file for one in found.requirements] == ["addons/requirements.txt"]


def test_a_repository_shaped_like_a_collection_of_modules_gives_each_of_them_once(
    read: Reading,
) -> None:
    """Sixty modules at the top, each again behind a link in `setup`, with one requirements.txt."""
    names = [f"module_{at:02}" for at in range(60)]
    behind = {name: {"odoo": {"addons": {name: link(f"../../../../{name}")}}} for name in names}
    tree = {name: module() for name in names}
    found = read({**tree, "setup": behind, "requirements.txt": b"openupgradelib\n"})
    assert [one.folder for one in found.modules] == names
    assert found.problems == []
    assert [one.name for one in found.requirements] == ["openupgradelib"]
