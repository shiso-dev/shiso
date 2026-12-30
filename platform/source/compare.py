"""What `deploy` asks about a commit: the number of its code, its Python packages and its add-on
folders. Only the worker may call `content_number` and `same_code`: they ask the Git service.

A commit has these only when it was read and nothing in it stops a deploy (state "ready")."""

from typing import Any

from django.conf import settings

from source import git_client
from source.commit_problems import repositories
from source.git_service.rules import MOST_SUBMODULES
from source.models import Commit

NUMBER_SECONDS = 300  # as for reading a commit (`source.reading.COMMIT_SECONDS`)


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


def content_number(commit: Commit) -> str:
    """The number for the statement, from SHISO's own copy, calculated once. Each submodule must be
    a repository of this project; the Git service looks at that again."""
    commit = _ready(commit)
    if commit.content_number:
        return commit.content_number
    repository = commit.repository
    known = repositories(repository.project_id)
    parts = []
    if len(commit.submodules) > MOST_SUBMODULES:
        raise NoNumber
    for one in commit.submodules:
        found = known.get((one["host"], one["place"]))
        if found is None:
            raise NoNumber
        parts.append((one["path"], found.pk, found.mark))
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
