"""What `deploy` asks about a commit: the number of its code, its Python packages and its add-on
folders. Only the worker may call `content_number`, `same_code` and `compare`: they ask the Git
service.

A commit has these only when it was read and nothing in it stops a deploy (state "ready")."""

from dataclasses import dataclass, field
from typing import Any

from django.conf import settings

from source import git_client, reading
from source.commit_problems import repositories
from source.git_client import GitServiceError
from source.git_service.rules import LARGEST_MESSAGE, MOST_SUBMODULES, Side, is_folder
from source.models import Commit

NUMBER_SECONDS = 300  # as for reading a commit (`source.reading.COMMIT_SECONDS`)
LARGEST_QUESTION = LARGEST_MESSAGE // 2  # bytes of the module folders of both commits
# Reasons of the Git service that are about the commits themselves, not about this moment.
UNJUDGED = (
    "contents", "odd_entry", "commit_gone", "loose", "time", "submodules", "answer",
    "too_many_files", "too_many_links", "links_too_long",
)  # fmt: skip
UNKNOWN_OLD = "The running commit is not known, or it is not ready."
NOT_COMPARABLE = "SHISO cannot compare the two commits."


class NoNumber(Exception):
    """The commit is not ready, so there is nothing to say about its code. The text is for a
    person."""

    def __init__(self) -> None:
        super().__init__("This commit is not ready: it has problems, or SHISO has not read it.")


def _ready(commit: Commit) -> Commit:
    """The commit as it is now, not as the caller last saw it."""
    found = Commit.objects.select_related("repository").filter(pk=commit.pk, state="ready").first()
    if found is None:
        raise NoNumber
    return found


def _parts(commit: Commit) -> list[tuple[str, int, str]] | None:
    """Of each submodule its folder, its repository and that one's mark. None when one of them is no
    repository of the project (any more), or there are more than the limit."""
    if len(commit.submodules) > MOST_SUBMODULES:
        return None
    known = repositories(commit.repository.project_id)
    found = [(one["path"], known.get((one["host"], one["place"]))) for one in commit.submodules]
    if any(repository is None for _, repository in found):
        return None
    return [(path, repository.pk, repository.mark) for path, repository in found if repository]


def content_number(commit: Commit) -> str:
    """The number for the statement, from SHISO's own copy, calculated once. Each submodule must be
    a repository of this project; the Git service looks at that again."""
    commit = _ready(commit)
    if commit.content_number:
        return commit.content_number
    repository = commit.repository
    parts = _parts(commit)
    if parts is None:
        raise NoNumber
    number = git_client.number(
        settings.SHISO_GIT_SERVICE, repository.pk, repository.mark, repository.project_id,
        commit.number, parts, NUMBER_SECONDS,
    )  # fmt: skip
    # Not when it was asked to be read again meanwhile.
    same = Commit.objects.filter(pk=commit.pk, state="ready", asked_at=commit.asked_at)
    if not same.update(content_number=number):
        raise NoNumber
    return number


def same_code(first: Commit, second: Commit) -> bool:
    """Whether both hold the same files, whatever their numbers in Git are."""
    return content_number(first) == content_number(second)


def requirements(commit: Commit) -> list[dict[str, Any]]:
    """Each line of each requirements.txt that counts, as data: file, line, name, rule, condition
    and marks (`git_service.rules.MARKS`)."""
    lines: list[dict[str, Any]] = _ready(commit).requirements
    return lines


def addons_folders(commit: Commit) -> list[str]:
    """The folders that hold modules, in the order in which Odoo is to look, relative to the
    placed code; "" is its top. A copy that another one hides adds no folder."""
    modules = _ready(commit).modules.filter(hidden=False).order_by("position")
    return list(dict.fromkeys(one.folder.rpartition("/")[0] for one in modules))


@dataclass(frozen=True)
class Module:
    name: str
    old_version: str  # "" for a module that is added
    new_version: str  # "" for a module that is removed
    files: list[str] = field(default_factory=list)  # changed ones, from the module's folder


@dataclass(frozen=True)
class Package:
    name: str
    old_rule: str | None  # None: not asked for; "": no version
    new_rule: str | None


@dataclass(frozen=True)
class Comparison:
    """What differs from `old` to `new`. When `everything_new` says why, nothing was compared:
    `added` has every module of `new` and `packages` every one it asks for."""

    everything_new: str
    added: list[Module]
    removed: list[Module]
    changed: list[Module]
    packages: list[Package]
    addons_folders_changed: bool


def compare(old: Commit | None, new: Commit) -> Comparison:
    """`old`: what runs now, None when that is not known. NoNumber when `new` is not ready, and
    GitServiceError when the Git service cannot say now."""
    new = _ready(new)
    after = _modules(new)
    ready = old and Commit.objects.select_related("repository").filter(
        pk=old.pk, state="ready", repository=new.repository_id
    )  # fmt: skip
    old = ready.first() if ready else None
    if old is None:
        return _all_new(new, after, UNKNOWN_OLD)
    before = _modules(old)
    try:
        files = _changed_files(old, new, before, after)
    except GitServiceError as error:
        if error.reason not in UNJUDGED:
            raise
        return _all_new(new, after, f"{NOT_COMPARABLE} {error}")
    if files is None:
        return _all_new(new, after, NOT_COMPARABLE)
    changed = [
        Module(name, before[name][1], after[name][1], files.get(name, []))
        for name in sorted(before.keys() & after.keys())
        if name in files or before[name][1] != after[name][1]
    ]
    return Comparison(
        "",
        [Module(name, "", after[name][1]) for name in sorted(after.keys() - before.keys())],
        [Module(name, before[name][1], "") for name in sorted(before.keys() - after.keys())],
        changed,
        _packages(old, new),
        addons_folders(old) != addons_folders(new),
    )


def _modules(commit: Commit) -> dict[str, tuple[str, str]]:
    """By name the folder and version of each module that Odoo would load."""
    found = commit.modules.filter(hidden=False).order_by("name")
    return {one.name: (one.folder, one.version) for one in found}


def _changed_files(
    old: Commit,
    new: Commit,
    before: dict[str, tuple[str, str]],
    after: dict[str, tuple[str, str]],
) -> dict[str, list[str]] | None:
    """Asked of the Git service for the modules that both have; None when it cannot be asked."""
    old_parts, new_parts = _parts(old), _parts(new)
    if new_parts is None:
        raise NoNumber
    if old_parts is None:
        return None
    both = sorted(before.keys() & after.keys())
    if not both:
        return {}
    sides = [
        Side(commit.number, parts, [modules[name][0] for name in both])
        for commit, parts, modules in ((old, old_parts, before), (new, new_parts, after))
    ]
    folders = [folder for side in sides for folder in side.folders]
    size = sum(len(folder.encode()) + 4 for folder in folders)
    # A module's folder can be longer than what the service takes, through links and submodules.
    if size > LARGEST_QUESTION or not all(map(is_folder, folders)):
        return None
    repository = new.repository
    return git_client.compare(
        settings.SHISO_GIT_SERVICE, repository.pk, repository.mark, repository.project_id,
        sides[0], sides[1], NUMBER_SECONDS,
    )  # fmt: skip


def _rules(commit: Commit) -> dict[str, tuple[str, str]]:
    """By the name as pip compares it: the package as written and its version rules."""
    found: dict[str, tuple[str, list[str]]] = {}
    for row in reading.packages(commit):
        found.setdefault(reading.normal(row["package"]), (row["package"], []))[1].append(
            row["rule"]
        )
    return {name: (package, ", ".join(rules)) for name, (package, rules) in found.items()}


def _packages(old: Commit | None, new: Commit) -> list[Package]:
    """The Python packages whose version rules differ."""
    before, after = _rules(old) if old else {}, _rules(new)
    found = []
    for name in sorted(before.keys() | after.keys()):
        was, now = before.get(name), after.get(name)
        if (was and was[1]) != (now and now[1]):
            shown = (now or was or ("", ""))[0]
            found.append(Package(shown, was[1] if was else None, now[1] if now else None))
    return found


def _all_new(new: Commit, modules: dict[str, tuple[str, str]], why: str) -> Comparison:
    added = [Module(name, "", version) for name, (_, version) in sorted(modules.items())]
    return Comparison(why, added, [], [], _packages(None, new), True)
