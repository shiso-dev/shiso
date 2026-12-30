"""What can be wrong with a commit, in words: whether it stops a deploy, what it is and what to do.
What is true of the commit itself is stored (`CommitProblem`); what depends on the repositories of
the project or on an environment's Odoo is worked out here, for the person who looks."""

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

from rest_framework.request import Request

from base.accounts.authority import visible_environments
from base.accounts.scoping import authority_of
from base.inheritance import compute
from base.tenancy.models import Environment
from source.models import BranchCommit, Commit, CommitProblem, Repository

STOPS, REMARK = "Stops a deploy", "Remark"
ONLY_DATA = "Write the manifest as one plain dictionary, without code."
TO_SUBMODULE = "Add it to the project as a repository with the use Submodule."

# By kind: whether it stops a deploy, the text and what to do. A text can name its details.
KINDS: dict[str, tuple[bool, str, str]] = {
    "unreadable": (True, "SHISO cannot read this commit. {why}", "Push a new commit."),
    "manifest": (True, "The manifest is not plain data, so Odoo cannot read it.", ONLY_DATA),
    "manifest_large": (
        True,
        "The manifest is larger than the limit.",
        "Make it smaller. An administrator can change the limit in Settings.",
    ),
    "manifest_ended": (
        True, "Reading the manifest took too much memory or time.", ONLY_DATA,
    ),
    "requirements_large": (
        True,
        "This file is larger or longer than SHISO reads.",
        "Make it smaller.",
    ),
    "requirements_ended": (
        True, "Reading this file took too much memory or time.", "Make it smaller.",
    ),
    "link": (
        True,
        "This link leads out of the repository, or in a circle.",
        "Remove it, or let it lead to something in this repository.",
    ),
    "link_nested": (
        True,
        "This link leads into a module. SHISO does not look for other modules in there.",
        "Let it lead to a module, or to a folder of modules.",
    ),
    "entry": (
        True, "This is no file, link or submodule.", "Remove it from the repository.",
    ),
    "name": (
        True,
        "The name of this folder has characters that cannot be shown, or is too long.",
        "Rename it.",
    ),
    "lfs": (
        True,
        "Only a pointer of Git LFS. SHISO does not fetch the file itself.",
        "Store the file in the repository without Git LFS.",
    ),
    "compiled": (
        True,
        "Compiled Python. It could run instead of the source.",
        "Remove it from the repository, and add *.pyc and __pycache__ to .gitignore.",
    ),
    "submodule_path": (
        True, "A submodule cannot lie at this path.", "Move the submodule to a plain folder.",
    ),
    "submodule_address": (
        True,
        "The file .gitmodules has no address for this submodule that SHISO accepts.",
        "Use https://host/path or git@host:path there, without a password.",
    ),
    "submodule_nested": (
        True,
        "The submodule {outer} has a submodule of its own: {inner}.",
        "Add {inner} to the main repository as a submodule.",
    ),
    "hidden": (
        False, "Another copy of {name} comes first: {first}.", "Remove the copy you do not need.",
    ),
    "package_unnamed": (
        False,
        "{modules} needs the Python package {package}, and no requirements.txt names it.",
        "Name it in requirements.txt, unless Odoo itself needs it.",
    ),
    "line_unpinned": (
        False, "{package} has no exact version.", "Write the exact version, for example ==1.2.",
    ),
    "line_bad": (False, "SHISO cannot read this line.", "Correct it: one package in each line."),
    "line_address": (
        False, "A package from a web address.", "Name the package and its version instead.",
    ),
    "line_path": (
        False, "A package from a local path.", "Name the package and its version instead.",
    ),
    "line_editable": (
        False, "An editable install (-e).", "Name the package and its version instead.",
    ),
    "line_other_file": (
        False,
        "This line refers to another file, which SHISO does not read.",
        "Write its packages into this file.",
    ),
    "line_index": (
        False, "This line chooses another package index.", "Remove it.",
    ),
}  # fmt: skip

NO_REPOSITORY = "{place} is no repository of this project."
LOOSE = "This commit is on no branch or tag of {place}."
NOT_FETCHED = "SHISO has not fetched {place} yet."
WAITS = "SHISO goes on when it has fetched the repository."
FORK = "Push the commit to a branch there. Add the fork as its own repository if it is only there."
OTHER_ODOO = "Made for Odoo {series}, and {environment} has Odoo {version}: {names}."
OLD_MANIFEST = (
    "The manifest is __openerp__.py, which Odoo {version} on {environment} does not read: {names}."
)
OTHER_VERSION = "Use the branch of the module for that version."
RENAME = "Rename it to __manifest__.py."
SERIES = re.compile(
    r"(\d{1,2}\.0)\.\d+\.\d+(?:\.\d+)?"
)  # as Odoo itself writes it before a version
LAST_WITH_OLD_MANIFEST = 18
MOST_NAMED = 5


def problem(kind: str, file: str, **details: Any) -> CommitProblem:
    """Not saved, and without its commit."""
    stops, text, _ = KINDS[kind]
    return CommitProblem(kind=kind, file=file, text=text.format(**details), stops=stops)


def _todo(kind: str) -> str:
    """For a text with details, without them: the text beside it has them."""
    words = KINDS[kind][2]
    return words.format(inner="it")


def _row(file: str, text: str, todo: str, stops: bool) -> dict[str, str]:
    effect = STOPS if stops else REMARK
    return {"effect": effect, "text": text, "file": file, "what_to_do": todo}


def shown(commit: Commit, request: Request) -> list[dict[str, str]]:
    """Everything a person should know about the commit, what stops a deploy first."""
    rows = [_row(o.file, o.text, _todo(o.kind), o.stops) for o in commit.problems.all()]
    rows += waiting(commit) + _for_environments(commit, request)
    return sorted(rows, key=lambda row: (row["effect"] != STOPS, row["file"], row["text"]))


def waiting(commit: Commit) -> list[dict[str, str]]:
    """Why its submodules hold it up now. They are looked for in its own project only: that another
    one has such a repository must not show."""
    if commit.state == "reading":
        return []
    known = repositories(commit.repository.project_id)
    rows = []
    for one in commit.submodules:
        place = f"{one['host']}/{one['place']}"
        if (one["host"], one["place"]) not in known:
            text, todo = NO_REPOSITORY, TO_SUBMODULE
        elif one["found"]:
            continue
        else:
            text, todo = (LOOSE, FORK) if one["found"] is False else (NOT_FETCHED, WAITS)
        rows.append(_row(one["path"], text.format(place=place), todo, True))
    return rows


def repositories(project: int) -> dict[tuple[str, str], Repository]:
    return {(one.host, one.path): one for one in Repository.objects.filter(project=project)}


def versions_of(environments: Sequence[Environment], request: Request) -> dict[Any, str]:
    """The Odoo of each environment, as far as this person may see it."""
    return compute(environments, request, "odoo_version")["odoo_version"]


def _for_environments(commit: Commit, request: Request) -> list[dict[str, str]]:
    """What does not fit the Odoo of an environment that follows a branch with this commit, and
    that the person sees."""
    modules = [one for one in commit.modules.all() if not one.hidden]
    on = BranchCommit.objects.filter(commit=commit, gone=False).values("branch")
    seen = visible_environments(authority_of(request)).filter(code_branch__branch__in=on)
    environments = list(seen.order_by("name")) if modules else []
    rows = []
    versions = versions_of(environments, request) if environments else {}
    for environment in environments:
        found = re.fullmatch(r"(\d+)\.(\d+)\b[^,]*", versions[environment.pk])
        if not found:  # not known, or two Odoos
            continue
        version = f"{found[1]}.{found[2]}"
        words = {"version": version, "environment": environment.name}
        for series, names in _by_series(modules, version).items():
            text = OTHER_ODOO.format(series=series, names=few(names), **words)
            rows.append(_row("", text, OTHER_VERSION, False))
        old = [one.name for one in modules if one.manifest == "__openerp__.py"]
        if old and int(found[1]) > LAST_WITH_OLD_MANIFEST:
            text = OLD_MANIFEST.format(names=few(old), **words)
            rows.append(_row("", text, RENAME, False))
    return rows


def _by_series(modules: Iterable[Any], version: str) -> dict[str, list[str]]:
    """The modules for another version. One that names none says nothing."""
    found = defaultdict(list)
    for module in modules:
        series = SERIES.fullmatch(module.version)
        if series and series[1] != version:
            found[series[1]].append(module.name)
    return found


def few(names: list[str]) -> str:
    more = len(names) - MOST_NAMED
    return ", ".join(names[:MOST_NAMED]) + (f" and {more} more" if more > 0 else "")
