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
from source.git_service.contents import MOST_LINES as MOST_REQUIREMENTS
from source.git_service.contents import MOST_MODULES, MOST_SYMLINKS
from source.git_service.number import LONGEST_PART, MOST_FILES, MOST_PARTS
from source.git_service.rules import LONGEST_NAME, MOST_SUBMODULES, REASONS
from source.git_service.tree import LONGEST_LINK
from source.models import BranchCommit, Commit, CommitProblem, Repository
from source.submodules import is_enterprise

STOPS, REMARK = "Stops a deploy", "Remark"
# How the badge of each looks.
LOOKS = {
    STOPS: {"tone": "danger", "icon": "cross"},
    REMARK: {"tone": "warning", "icon": "warning"},
}
# A larger limit reads no commit again, so the advice says from when it counts.
RAISE_LIMIT = (
    "Make it smaller, or ask an administrator to raise Maximum manifest size (MB) in Settings. "
    "That counts from the next commit."
)
ONLY_DATA = "Write the manifest as one plain dictionary, without code."
LEAVE_OUT = "Remove what is not needed."
TO_SUBMODULE = "Add it to the project as a repository with the use Submodule."

# By kind: whether it stops a deploy, the text and what to do. A text can name its details.
KINDS: dict[str, tuple[bool, str, str]] = {
    "unreadable": (True, "SHISO cannot read this commit. {why}", "{todo}"),
    "manifest": (True, "The manifest is not plain data, so Odoo cannot read it.", ONLY_DATA),
    "manifest_syntax": (
        True, "Python cannot read the manifest: a mistake in line {line}.", "Correct it.",
    ),
    "manifest_large": (True, "The manifest is larger than the limit of {mb} MB.", RAISE_LIMIT),
    "manifest_ended": (
        True, "Reading the manifest took too much memory or time.", ONLY_DATA,
    ),
    "requirements_large": (
        True, "This file is larger than {mb} MB or has more than {lines} lines.", RAISE_LIMIT,
    ),
    "requirements_ended": (
        True, "Reading this file took too much memory or time.", "Make it smaller.",
    ),
    "link": (
        True,
        "This link leads out of the repository, or in a circle.",
        "Remove it, or let it lead to something in this repository.",
    ),
    "long_link": (
        True,
        f"The target of this link is {LONGEST_LINK:,} bytes or longer, more than a server takes.",
        "Make the target shorter.",
    ),
    "deep_path": (
        True,
        f"SHISO cannot place this path on a server: more than {MOST_PARTS} folders deep, "
        f"{LONGEST_NAME:,} bytes or longer, a name in it longer than {LONGEST_PART} bytes, "
        "there twice, or named .git.",
        "Rename or remove it.",
    ),
    "no_files": (True, "It holds no file.", "Add a file and push."),
    "many_files": (
        True, "It holds {value} files, more than the {limit} that SHISO can deploy.", LEAVE_OUT,
    ),
    "much_room": (
        True,
        "Its files take {value} MB on a disk, more than the {limit} MB that a server takes.",
        LEAVE_OUT,
    ),
    "long_names": (
        True,
        "The names of its files take {value} MB, more than the {limit} MB that SHISO can deploy.",
        LEAVE_OUT,
    ),
    "many_links": (
        True, "It holds {value} links, more than the {limit} that a server takes.", LEAVE_OUT,
    ),
    "long_links": (
        True,
        "The paths and targets of its links take {value} MB, more than the {limit} MB that a "
        "server takes.",
        LEAVE_OUT,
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
    "extension": (
        False,
        "A compiled extension. Python loads it instead of the source of the same name.",
        "Remove it from the repository, unless the module is meant to ship it.",
    ),
    "submodule_path": (
        True, "A submodule cannot lie at this path.", "Move the submodule to a plain folder.",
    ),
    "submodule_address": (
        True,
        "The file .gitmodules has no address for this submodule that SHISO accepts.",
        "Use https://host/path or git@host:path there, without a password.",
    ),
    "submodule_enterprise": (
        True,
        "Odoo Enterprise is not fetched together with a project's code.",
        "Remove this submodule.",
    ),
    "submodule_nested": (
        True,
        "The submodule {outer} has a submodule of its own, {place}, at {path}.",
        "Add {place} to the main repository as a submodule.",
    ),
    "submodule_nested_unknown": (
        True,
        "The submodule {outer} has a submodule of its own at {path}, without an address that "
        "SHISO accepts.",
        "Use https://host/path or git@host:path in the .gitmodules of {outer}.",
    ),
    "hidden": (
        False, "Another copy of {name} comes first: {first}.", "Remove the copy you do not need.",
    ),
    "package_unnamed": (
        False,
        "{modules} needs the Python package {package}, and no requirements.txt names it.",
        "Name it in requirements.txt, because Odoo does not always bring it.",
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
LOOSE = "The submodule's commit {commit} is on no branch or tag of {place}."
NOT_FETCHED = "SHISO has not fetched {place} yet."
WAITS = "SHISO goes on when it has fetched the repository."
FORK = "Push that commit to a branch there. Add the fork as its own repository if it is only there."
RUNS_ON = "Odoo {version} runs on {environments}."
OTHER_ODOO = "{names} {are} made for Odoo {series}. " + RUNS_ON
OLD_MANIFEST = (
    "The manifest is __openerp__.py, which Odoo {version} does not read: {names}. " + RUNS_ON
)
OTHER_VERSION = "Use the module's branch for Odoo {version}."
# What the official images of Odoo 17, 18, 19 and 20 all bring; a module that names one of these
# needs nothing more. To be looked at again for each new Odoo.
ODOO_BRINGS = frozenset(
    "babel chardet cryptography docutils freezegun geoip2 gevent greenlet idna "
    "jinja2 libsass lxml markupsafe num2words ofxparse passlib pillow "
    "polib psutil psycopg2 pyopenssl pyserial python-dateutil python-ldap python-stdnum "
    "pyusb qrcode reportlab requests rjsmin urllib3 vobject werkzeug xlrd xlsxwriter "
    "zeep".split()
)
RENAME = "Rename it to __manifest__.py."
SERIES = re.compile(
    r"(\d{1,2}\.0)\.\d+\.\d+(?:\.\d+)?"
)  # as Odoo itself writes it before a version
LAST_WITH_OLD_MANIFEST = 18
MOST_NAMED = 5


def problem(kind: str, file: str, words: str = "", **details: Any) -> CommitProblem:
    """Not saved, and without its commit. `words`: the entry of KINDS, when not the kind's own."""
    stops, text, todo = KINDS[words or kind]
    return CommitProblem(
        kind=kind, file=file, stops=stops,
        text=text.format(**details), what_to_do=todo.format(**details),
    )  # fmt: skip


# By what `number.excess` names: the kind of problem, and whether it is counted in MB.
TOO_LARGE = {
    "files": ("many_files", False), "room": ("much_room", True), "names": ("long_names", True),
    "answers": ("long_names", True), "links": ("many_links", False),
    "link_bytes": ("long_links", True),
}  # fmt: skip


def too_much(what: str, value: int, limit: int) -> CommitProblem:
    kind, in_mb = TOO_LARGE[what]
    unit = 1024**2 if in_mb else 1  # rounded up, so that the value never looks like the limit
    return problem(kind, "", value=f"{-(-value // unit):,}", limit=f"{limit // unit:,}")


# Why a commit cannot be read, and what to do; of other reasons `REASONS` says why.
PUSH = "Push a new commit."
TOO_MUCH = (
    "It holds more files or modules than SHISO can read.",
    f"Remove what is not needed. SHISO reads up to {MOST_MODULES:,} modules, "
    f"{MOST_REQUIREMENTS:,} lines of requirements.txt, {MOST_SUBMODULES} submodules, "
    f"{MOST_SYMLINKS:,} symbolic links, {MOST_FILES:,} files, and "
    "folders of modules with paths of up to 1,000 characters and 2,000 bytes.",
)
UNREADABLE = {
    "contents": TOO_MUCH,
    "answer": TOO_MUCH,
    "time": (
        "It took too long.",
        "SHISO does not try it again. Make the commit smaller and push it.",
    ),
    "misfit": ("The Git service's answer did not fit.", PUSH),
    "error": ("SHISO failed while reading it.", PUSH),
    "commit_gone": ("It is not in the repository any more.", PUSH),
    "loose": ("It is on no branch or tag of the repository.", PUSH),
}
TRIES_AGAIN = "SHISO tries again by itself."


def unreadable(reason: str, again: bool) -> CommitProblem:
    why, todo = UNREADABLE.get(reason, (REASONS.get(reason, ""), PUSH))
    return problem("unreadable", "", why=why, todo=TRIES_AGAIN if again else todo)


def _row(file: str, text: str, todo: str, stops: bool) -> dict[str, str]:
    effect = STOPS if stops else REMARK
    return {"effect": effect, "text": text, "file": file, "what_to_do": todo}


def shown(commit: Commit, request: Request) -> list[dict[str, str]]:
    """Everything a person should know about the commit, what stops a deploy first."""
    rows = [_row(o.file, o.text, o.what_to_do, o.stops) for o in commit.problems.all()]
    rows += waiting(commit) + _for_environments(commit, request)
    return sorted(rows, key=lambda row: (row["effect"] != STOPS, row["file"], row["text"]))


# The problems that leave a submodule unread, beside those of `waiting`.
UNREAD = ("submodule_address", "submodule_path", "submodule_nested", "submodule_enterprise")


def unread(commit: Commit) -> list[str]:
    """The folders of the submodules whose modules are missing on this page."""
    paths = [row["file"] for row in waiting(commit)]
    paths += [one.file for one in commit.problems.all() if one.kind in UNREAD]
    return sorted(set(paths))


def waiting(commit: Commit) -> list[dict[str, str]]:
    """Why its submodules hold it up now. They are looked for in its own project only: that another
    one has such a repository must not show."""
    if commit.state == "reading":
        return []
    known = repositories(commit.repository.project_id)
    rows = []
    for one in commit.submodules:
        if is_enterprise((one["host"], one["place"])):  # a problem of the commit itself
            continue
        place = f"{one['host']}/{one['place']}"
        if (one["host"], one["place"]) not in known:
            text, todo = NO_REPOSITORY, TO_SUBMODULE
        elif one["found"]:
            continue
        else:
            text, todo = (LOOSE, FORK) if one["found"] is False else (NOT_FETCHED, WAITS)
        words = text.format(place=place, commit=one["commit"][:7])
        rows.append(_row(one["path"], words, todo, True))
    return rows


def repositories(project: int) -> dict[tuple[str, str], Repository]:
    return {(one.host, one.path): one for one in Repository.objects.filter(project=project)}


def versions_of(environments: Sequence[Environment], request: Request) -> dict[Any, str]:
    """The Odoo of each environment, as far as this person may see it."""
    if "odoo_version" not in getattr(Environment, "_computed", {}):
        return {}  # `discovery`, which brings it, is not installed
    return compute(environments, request, "odoo_version")["odoo_version"]


def _for_environments(commit: Commit, request: Request) -> list[dict[str, str]]:
    """What does not fit the Odoo of an environment that follows a branch with this commit, and
    that the person sees."""
    modules = [one for one in commit.modules.all() if not one.hidden]
    on = BranchCommit.objects.filter(commit=commit, gone=False).values("branch")
    seen = visible_environments(authority_of(request)).filter(code_branch__branch__in=on)
    environments = list(seen.select_related("project").order_by("name")) if modules else []
    old = [one.name for one in modules if one.manifest == "__openerp__.py"]
    rows = []
    for version, names in _by_version(environments, request).items():
        words = {"version": version, "environments": few(names)}
        todo = OTHER_VERSION.format(version=version)
        for series, made in _by_series(modules, version).items():
            are = "are" if len(made) > 1 else "is"
            text = OTHER_ODOO.format(series=series, names=few(made), are=are, **words)
            rows.append(_row("", text, todo, False))
        if old and int(version.partition(".")[0]) > LAST_WITH_OLD_MANIFEST:
            rows.append(_row("", OLD_MANIFEST.format(names=few(old), **words), RENAME, False))
    return rows


def _by_version(environments: list[Environment], request: Request) -> dict[str, list[str]]:
    """The names of the environments with each Odoo. One whose Odoo is not known, or that has two,
    says nothing."""
    found = defaultdict(list)
    versions = versions_of(environments, request) if environments else {}
    for environment in environments:
        if version := re.fullmatch(r"(\d+\.\d+)\b[^,]*", versions.get(environment.pk, "")):
            found[version[1]].append(
                environment.name.removeprefix(f"{environment.project.name} / ")
            )
    return found


def _by_series(modules: Iterable[Any], version: str) -> dict[str, list[str]]:
    """The modules for another version. One that names none says nothing."""
    found = defaultdict(list)
    for module in modules:
        series = SERIES.fullmatch(module.version)
        if series and series[1] != version:
            found[series[1]].append(module.name)
    return found


def few(names: list[str], count: int | None = None) -> str:
    """The first of `names`. `count` when there are more than these."""
    more = (len(names) if count is None else count) - MOST_NAMED
    return ", ".join(names[:MOST_NAMED]) + (f" and {more} more" if more > 0 else "")
