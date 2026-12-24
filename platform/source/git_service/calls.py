"""The calls: `host_key` asks a host who it is, `branches` for its branches, `can_write` whether the
key may change the repository; `fetch` brings the copy up to date."""

import contextlib
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from source.git_service.git import ENVIRONMENT, Git, git_for
from source.git_service.processes import finish, start
from source.git_service.rules import COMMIT, HOST_KEY, Call, Refused, copy_of, is_branch

HEADS = "refs/heads/"
KEPT = {"objects", "refs", "packed-refs"}  # of a copy; all else is made new for each fetch
CONFIG = "[core]\n\trepositoryformatversion = 0\n\tbare = true\n"
FETCHED = re.compile(r"([0-9a-f]{40})\t(?:not-for-merge)?\tbranch '(\S+)' of ")


def branches(call: Call, store: Path, authority: str | None) -> dict[str, Any]:
    with git_for(call, time.monotonic() + call.seconds, authority) as git:
        listed = git.ask_host("ls-remote", "--heads", call.address.url)
    found, left_out = {}, 0
    for line in listed.splitlines():
        number, _, name = line.decode(errors="replace").partition("\t" + HEADS)
        if len(number) == 64:
            raise Refused("sha256")
        if COMMIT.fullmatch(number) and is_branch(name) and "\ufffd" not in name:
            found[name] = number
        else:
            left_out += 1
    return {"branches": found, "left_out": left_out}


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


def clean(copy: Path) -> None:
    """Remove what a killed fetch left, and whatever else Git would read in this folder: a
    configuration, hooks, a pointer to another folder."""
    for entry in copy.iterdir():
        if entry.name not in KEPT:
            _remove(entry)
    _remove(copy / "objects" / "info")
    for lock in (copy / "refs").rglob("*.lock"):
        lock.unlink()


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _prepare(copy: Path) -> None:
    for folder in ("objects/pack", "refs/heads"):
        (copy / folder).mkdir(parents=True, exist_ok=True)
    clean(copy)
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


def _parents(name: str) -> set[str]:
    parts = name.split("/")
    return {"/".join(parts[:n]) for n in range(1, len(parts))}


def _set_branches(git: Git, copy: Path, commits: dict[str, str]) -> None:
    """Git keeps no `a` beside `a/b`. When the host has one now, the other is gone there."""
    known = git.run(f"--git-dir={copy}", "for-each-ref", "--format=%(refname)", HEADS)
    above = {parent for name in commits for parent in _parents(name)}
    for ref in known.decode().splitlines():
        name = ref.removeprefix(HEADS)
        if name in above or _parents(name) & commits.keys():
            git.run(f"--git-dir={copy}", "update-ref", "-d", ref)
    updates = "".join(f"update {HEADS}{name}\0{new}\0\0" for name, new in commits.items())
    git.run(f"--git-dir={copy}", "update-ref", "-z", "--stdin", said=updates.encode())


def fetch(call: Call, store: Path, authority: str | None) -> dict[str, Any]:
    """New objects wait in `incoming` until all of them are there and Git has checked them; only
    then do they join the copy, and only then do its branches move. So a fetch that ends anywhere
    leaves the copy as it was.

    shortcut: each fetch adds one pack and nothing joins them; needed before a repository has had
    some hundred fetches: `git repack -a -d -k`, which keeps commits that are on no branch now."""
    deadline = time.monotonic() + call.seconds
    copy = copy_of(store, call.repository)
    if copy.lstat().st_uid != os.getuid():  # never take over what another one has made
        raise PermissionError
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
                said="".join(f"{HEADS}{name}\n" for name in call.branches).encode(),
                env={
                    "GIT_OBJECT_DIRECTORY": str(incoming),
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects),
                },
                over=lambda: before + _size(incoming) > call.size,
            )
            lines = (copy / "FETCH_HEAD").read_text("utf-8").splitlines()
            commits = {m[2]: m[1] for m in map(FETCHED.match, lines) if m}
            if commits.keys() != set(call.branches):
                raise Refused("failed")
            _move_in(copy)
            _set_branches(git, copy, commits)
        finally:
            _remove(incoming)
        return {"branches": commits, "size": _size(objects)}
