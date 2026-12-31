"""The calls: `host_key` asks a host who it is, `branches` for its branches, `can_write` whether the
key may change the repository; `fetch` brings the copy up to date, `commits` reads
it and `forget` removes it."""

import contextlib
import os
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

from source.git_service.git import ENVIRONMENT, Git, git_for
from source.git_service.processes import finish, start
from source.git_service.rules import (
    COMMIT,
    HOST_KEY,
    LAST_SECOND,
    Call,
    Refused,
    copy_of,
    is_branch,
    plain,
)

HEADS, TAGS = "refs/heads/", "refs/tags/"
KINDS = {"branch": HEADS, "tag": TAGS}  # as Git calls them in FETCH_HEAD
MOST_PACKS = 50  # then they are joined: each one is a file more that Git opens
KEPT = {"objects", "packed-refs", "mark", "project"}  # of a copy; all else is new for each fetch
CONFIG = "[core]\n\trepositoryformatversion = 0\n\tbare = true\n"
FETCHED = re.compile(r"([0-9a-f]{40})\t(?:not-for-merge)?\t(branch|tag) '(\S+)' of ")


def branches(call: Call, store: Path, authority: str | None) -> dict[str, Any]:
    """And the tags, when asked. `left_out` counts branches only."""
    tags = ["--tags"] if call.with_tags else []
    with git_for(call, time.monotonic() + call.seconds, authority) as git:
        listed = git.ask_host("ls-remote", "--heads", *tags, call.address.url)
    found: dict[str, dict[str, str]] = {HEADS: {}, TAGS: {}}
    left_out = 0
    for line in listed.splitlines():
        number, _, ref = line.decode(errors="replace").partition("\t")
        kind = TAGS if ref.startswith(TAGS) else HEADS
        name = ref.removeprefix(kind)
        if len(number) == 64:
            raise Refused("sha256")
        if COMMIT.fullmatch(number) and is_branch(name) and "\ufffd" not in name:
            found[kind][name] = number
        else:
            left_out += kind == HEADS
    return {"branches": found[HEADS], "tags": found[TAGS], "left_out": left_out}


KEY_KINDS = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ssh-rsa")  # the one to prefer first


def host_key(call: Call, store: Path, authority: str | None) -> dict[str, Any]:
    """The key the host shows at the checked IP, for a person to compare. Nothing is sent to it."""
    command = ["ssh-keyscan", "-T", "10", "-p", str(call.address.port), "-t", "ed25519,ecdsa,rsa"]
    with tempfile.TemporaryDirectory(prefix="call-", ignore_cleanup_errors=True) as folder:
        process = start([*command, call.ip], Path(folder), ENVIRONMENT)
        _, output, _ = finish(process, time.monotonic() + call.seconds, 64 * 1024, lambda: False)
    shown = [line.partition(" ")[2] for line in output.decode(errors="replace").splitlines()]
    for kind in KEY_KINDS:
        for key in shown:
            if key.startswith(kind + " ") and HOST_KEY.fullmatch(key):
                return {"host_key": key}
    raise Refused("unreachable")


# Git's own words when the host has opened the push and there is nothing to send; and the sentences
# with which GitHub, Bitbucket, GitLab and Gitea say that this very key may only read. Anything else
# is no answer, and never counts as "read only": a disk or an archived repository is that too.
PUSH_OPENED = (re.compile(r"No refs in common and none specified"), "push_opened")
READ_ONLY = (
    re.compile(
        r"\bkey you are authenticating with has been marked as read.only"
        r"|\b(deploy|deployment) key is read.only"
        r"|\bdeploy key does not have write access"
        r"|\bdeploy key: \d+:.* is not authorized to write to ",
        re.IGNORECASE,
    ),
    "read_only",
)


def can_write(call: Call, store: Path, authority: str | None) -> dict[str, Any]:
    """Whether the host lets this key push. Asked from an empty repository, so that there is
    nothing to send, and as a dry run, so that nothing would be."""
    with git_for(call, time.monotonic() + call.seconds, authority) as git:
        empty = git.folder / "empty"
        _prepare(empty)
        ask = (f"--git-dir={empty}", "push", "--dry-run", "--all", call.address.url)
        try:
            git.run(*ask, failures=(PUSH_OPENED, READ_ONLY))
        except Refused as error:
            if error.reason == "read_only":
                return {"can_write": False}
            if error.reason != "push_opened":
                raise
        return {"can_write": True}


def _opened(call: Call, store: Path) -> Path:
    copy = copy_of(store, call.repository)
    if copy.lstat().st_uid != os.getuid():  # never take over what another one has made
        raise PermissionError
    return copy


def _claim(copy: Path, mark: str) -> None:
    """A number can come back after a restored database or a new installation, and the copy from
    before is another client's: without the right mark it goes, unread. The new mark comes last, so
    a removal that was cut short begins again."""
    if holds(copy / "mark", mark):
        return
    _empty(copy)
    (copy / "mark").write_text(mark)


def holds(path: Path, text: str) -> bool:
    """Whether the file says exactly this."""
    with contextlib.suppress(OSError):
        found = path.lstat()  # a pipe or a huge file would hold up who reads it
        if stat.S_ISREG(found.st_mode) and found.st_size == len(text):
            return path.read_bytes() == text.encode()
    return False


def _empty(copy: Path) -> None:
    """Also what a program left there in folders that it closed."""
    copy.chmod(0o700)
    for folder, inside, _ in os.walk(copy):
        for path in (Path(folder, name) for name in inside):
            if not path.is_symlink():
                path.chmod(0o700)
    for entry in copy.iterdir():
        _remove(entry)


def forget(call: Call, store: Path, authority: str | None) -> dict[str, Any]:
    """Empties the copy; the folder itself only the starter's program can take away."""
    with contextlib.suppress(FileNotFoundError):
        _empty(_opened(call, store))
    return {}


def clean(copy: Path) -> None:
    """Remove what a killed fetch left, and whatever else Git would read in this folder: a
    configuration, hooks, a pointer to another folder."""
    for entry in copy.iterdir():
        if entry.name not in KEPT:
            _remove(entry)
    _remove(copy / "objects" / "info")
    for half in (copy / "objects").glob("*/*tmp*"):  # of a joining that was cut short
        half.unlink()


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _prepare(copy: Path) -> None:
    (copy / "objects" / "pack").mkdir(parents=True, exist_ok=True)
    clean(copy)
    (copy / "refs" / "heads").mkdir(parents=True)  # Git wants the folders; `_set_refs` uses none
    (copy / "config").write_text(CONFIG)
    (copy / "HEAD").write_text(f"ref: {HEADS}main\n")
    (copy / "incoming").mkdir()


def _size(folder: Path) -> int:
    total = 0
    for path in folder.rglob("*"):
        with contextlib.suppress(OSError):  # Git renames its files meanwhile
            total += path.lstat().st_size
    return total


def _move_in(copy: Path) -> None:
    """The index of a pack last: Git looks at a pack only once it has one."""
    incoming = copy / "incoming"
    files = [p for p in incoming.rglob("*") if p.is_file() and p.suffix != ".keep"]
    for path in sorted(files, key=lambda p: p.suffix == ".idx"):
        target = copy / "objects" / path.relative_to(incoming)
        target.parent.mkdir(exist_ok=True)
        path.rename(target)


def _set_refs(copy: Path, wanted: dict[str, str]) -> None:
    """The copy has these and no others afterwards. All of them are lines of one file: as files of
    their own, the names a host chooses would fill the disk with folders."""
    lines = [f"{number} {ref}\n" for ref, number in sorted(wanted.items())]
    new = copy / "packed-refs.new"
    new.write_text("# pack-refs with: sorted \n" + "".join(lines), "utf-8")
    new.replace(copy / "packed-refs")


def _join_packs(git: Git, copy: Path) -> None:
    """Each fetch leaves one pack. `-k` keeps commits that are on no branch now: an environment may
    still run one. It needs the space of the copy a second time. When it does not get to the end,
    the copy is as it was, and the next fetch tries again."""
    if len(list((copy / "objects" / "pack").glob("*.pack"))) > MOST_PACKS:
        with contextlib.suppress(Refused):
            git.run(f"--git-dir={copy}", "repack", "-a", "-d", "-k", "-q")


def fetch(call: Call, store: Path, authority: str | None) -> dict[str, Any]:
    """New objects wait in `incoming` until all of them are there and Git has checked them; only
    then do they join the copy, and only then do its branches and tags move. So a fetch that ends
    anywhere leaves the copy as it was."""
    deadline = time.monotonic() + call.seconds
    copy = _opened(call, store)
    _claim(copy, call.mark)
    if not holds(copy / "project", str(call.project)):  # written for `/number`
        _remove(copy / "project")
        (copy / "project").write_text(str(call.project))
    asked = [HEADS + name for name in call.branches] + [TAGS + name for name in call.tags]
    with git_for(call, deadline, authority) as git:
        _prepare(copy)
        incoming, objects = copy / "incoming", copy / "objects"
        before = _size(objects)
        try:
            git.ask_host(
                f"--git-dir={copy}",
                "fetch",
                "--no-tags",
                "--no-recurse-submodules",
                "--stdin",
                call.address.url,
                said="".join(f"{ref}\n" for ref in asked).encode(),
                env={
                    "GIT_OBJECT_DIRECTORY": str(incoming),
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects),
                },
                over=lambda: before + _size(incoming) > call.size,
            )
            lines = (copy / "FETCH_HEAD").read_text("utf-8").splitlines()
            found = {KINDS[m[2]] + m[3]: m[1] for m in map(FETCHED.match, lines) if m}
            if found.keys() != set(asked):
                raise Refused("failed")
            _move_in(copy)
            _set_refs(copy, found)
        finally:
            _remove(incoming)
        _join_packs(git, copy)
        return {
            "branches": {name: found[HEADS + name] for name in call.branches},
            "tags": {name: found[TAGS + name] for name in call.tags},
            "size": _size(objects),
        }


NO_BRANCH = ((re.compile(r"unknown revision|bad revision"), "no_copy"),)
# Number, time, author and title of each commit. The widths keep a title of a hundred megabytes out
# of the answer; `plain` cuts for good.
LOOKS = "--format=%H%x00%ct%x00%<(400,trunc)%an%x00%<(400,trunc)%s"
MOST_WALKED = 100_000  # commits that a force push took away, newest first: 4 MB of answer


def commits(call: Call, store: Path, authority: str | None) -> dict[str, Any]:
    """Of each branch the newest commits in the copy, and which of the known ones it lost."""
    try:
        copy = _opened(call, store)
    except FileNotFoundError:
        raise Refused("no_copy") from None
    _claim(copy, call.mark)
    _prepare(copy)
    with git_for(call, time.monotonic() + call.seconds, authority) as git:
        found = {
            name: {
                "commits": _newest(git, copy, name, call.count),
                "gone": _lost(git, copy, name, known),
            }
            for name, known in call.known.items()
        }
    return {"branches": found}


def _newest(git: Git, copy: Path, name: str, count: int) -> list[list[Any]]:
    how = (
        "-z", f"--max-count={count}", "--no-notes", "--no-decorate", "--no-mailmap",
        "--encoding=UTF-8", LOOKS,
    )  # fmt: skip
    said = git.run(f"--git-dir={copy}", "log", *how, HEADS + name, "--", failures=NO_BRANCH)
    parts = said.decode(errors="replace").removesuffix("\0").split("\0")
    if len(parts) % 4:
        raise Refused("failed")
    return [
        [number, plain(title), plain(author), _second(at)]
        for number, at, author, title in zip(*[iter(parts)] * 4, strict=True)
    ]


def _second(text: str) -> int:
    return min(int(text), LAST_SECOND) if text.isdecimal() else 0


def _lost(git: Git, copy: Path, name: str, known: list[str]) -> list[str]:
    """The known commits that the branch does not hold any more: not in the copy at all, or only
    reached from a commit that is not on it."""
    if not known:
        return []
    ask = "".join(f"{number}\n" for number in known)
    listed = git.run(
        f"--git-dir={copy}", "cat-file", "--batch-check=%(objecttype)", said=ask.encode()
    )
    there = [n for n, kind in zip(known, listed.splitlines(), strict=True) if kind == b"commit"]
    ask = "".join(f"{number}\n" for number in there) + f"^{HEADS}{name}\n"
    walk = ("rev-list", f"--max-count={MOST_WALKED}", "--stdin")
    off = set(git.run(f"--git-dir={copy}", *walk, said=ask.encode()).decode().split())
    return [number for number in known if number in off or number not in set(there)]
