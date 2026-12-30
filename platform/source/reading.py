"""Reading what a commit holds: once, when it is the newest of a branch that an environment follows,
or when somebody opens it. It is part of a look (`source/checking.py`).

The Git service reads each repository alone; here the submodules join the main repository's folders,
as they will on the server. A commit whose submodule is no repository of the project, or not
fetched, waits; it is read again when a repository of the project is added, changed or fetched."""

import re
import time
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from base import retention
from base.configuration.values import settings_value
from source import git_client
from source import submodules as nesting
from source.addresses import AddressRefused
from source.commit_problems import few, problem, repositories, unreadable
from source.git_client import Contents, GitServiceError, Link, Module, Requirement, Submodule
from source.git_service.manifests import MOST_LINES
from source.git_service.tree import above, in_module
from source.models import Branch, Commit, CommitModule, CommitProblem, Repository

READ_SECONDS = 600  # for the commits of one look; what is left waits for the next one
COMMIT_SECONDS = 300  # for one commit with its submodules
CALL_SECONDS = 120  # for one repository of it
MOST_COPIES = 20_000  # of modules, counted through all links
LONGEST_WAY = 1000  # to a module, through links
MOST_PROBLEMS = 5000  # of a commit with its submodules
# These say nothing about the commit; the next look tries again.
PASSING = ("busy", "service", "no_copy")
# After a read that took too long; then no more, so that a hostile commit holds no lane for ever.
RETRY_AFTER = (timedelta(minutes=10), timedelta(hours=1), timedelta(hours=6), timedelta(hours=24))
GONE = ("no_copy", "commit_gone", "loose")  # a submodule's commit that is not there


def ask(commits: Any) -> None:
    """Have them read with the next look, which is due now; but a host that fails is asked no sooner
    for it."""
    now = timezone.now()
    repositories = list(commits.values_list("repository", flat=True).distinct())
    if commits.update(state="reading", asked_at=now, content_number=""):
        Repository.objects.filter(pk__in=repositories, failures=0).update(next_look_at=now)


def ask_again(project: int, *, gone: bool = False) -> None:
    """A repository of the project was added or fetched, or (`gone`) moved or deleted. A commit that
    is being read now has a new `asked_at` then, so what comes out does not count."""
    held_up = Q(state="reading")
    for missing in (None, False):  # also when another problem stops it anyway
        held_up |= Q(submodules__contains=[{"found": missing}])
    if gone:
        held_up |= Q(state__in=("ready", "problems")) & ~Q(submodules=[])
    ask(Commit.objects.filter(held_up, repository__project=project))


def read_due(repository: Repository) -> bool:
    """Read the commits of the repository that are due; False when some are left."""
    followed = Branch.objects.filter(
        repository=repository, environments__isnull=False, gone_since=None
    )
    due = Commit.objects.filter(repository=repository)
    due.filter(state="unread", number__in=followed.values("commit")).update(
        state="reading", asked_at=timezone.now()
    )
    now = timezone.now()  # asked now, so a commit that is tried again waits behind the others
    due.filter(retry_at__lte=now).update(state="reading", asked_at=now, retry_at=None)
    end = time.monotonic() + READ_SECONDS
    for commit in list(due.filter(state="reading").order_by("asked_at", "pk")):
        if time.monotonic() > end - COMMIT_SECONDS:
            break
        _read(commit)
    return not due.filter(state="reading").exists()


def shown_state(commit: Commit) -> str:
    """Nothing is being read from a repository that does not work."""
    stuck = commit.state == "reading" and commit.repository.state != "works"
    return "unread" if stuck else commit.state


def _read(commit: Commit) -> None:
    tries, retry_at = 0, None
    try:
        found = _Whole(commit)
        modules, requirements, problems = found.joined()
        submodules, waits = found.places, found.waits
    except GitServiceError as error:
        if error.reason in PASSING:
            return
        tries = commit.tries
        if error.reason == "time" and tries < len(RETRY_AFTER):
            tries, retry_at = tries + 1, timezone.now() + RETRY_AFTER[tries]
        modules, requirements, submodules, waits = [], [], [], False
        problems = [unreadable(error.reason, retry_at is not None)]
    stops = any(one.stops for one in problems)
    state = "problems" if stops else "waiting" if waits else "ready"
    for module in modules:
        module.commit = commit
    for one in problems:
        one.commit = commit
    with transaction.atomic():
        # Not when it was asked for again meanwhile, or is gone.
        same = Commit.objects.filter(pk=commit.pk, state="reading", asked_at=commit.asked_at)
        if not same.select_for_update().exists():
            return
        commit.modules.all().delete()
        commit.problems.all().delete()
        CommitModule.objects.bulk_create(modules, batch_size=retention.BATCH_SIZE)
        CommitProblem.objects.bulk_create(problems, batch_size=retention.BATCH_SIZE)
        same.update(
            state=state, submodules=submodules, requirements=requirements,
            tries=tries, retry_at=retry_at,
        )  # fmt: skip


def _join(*parts: str) -> str:
    return "/".join(part for part in parts if part)


def normal(package: str) -> str:
    """The name of a Python package as pip compares it, without a version behind it."""
    name = re.match(r"[A-Za-z0-9._-]*", package)
    return re.sub(r"[-_.]+", "-", name[0] if name else "").strip("-").lower()


def packages(commit: Commit) -> list[dict[str, str]]:
    """The Python packages a commit asks for: each with its version rule, and by which files and
    modules."""
    files: dict[tuple[str, str], tuple[str, list[str]]] = {}
    for one in commit.requirements:
        if one["name"]:
            rule = one["rule"] + (f"; {one['condition']}" if one["condition"] else "")
            _, who = files.setdefault((normal(one["name"]), rule), (one["name"], []))
            who.append(one["file"])
    needed: dict[str, tuple[str, list[str]]] = {}
    for module in commit.modules.all():
        for package in [] if module.hidden else module.python:
            needed.setdefault(normal(package), (package, []))[1].append(module.name)
    for name, (package, _) in needed.items():
        if not any(named == name for named, _ in files):
            shown = re.match(r"[A-Za-z0-9._-]+", package)
            files[(name, "")] = (shown[0] if shown else package, [])
    return [
        {"package": package, "rule": rule,
         "asked_by": ", ".join(dict.fromkeys([*who, *needed.get(name, ("", []))[1]]))}
        for (name, rule), (package, who) in sorted(files.items())
    ]  # fmt: skip


@dataclass(frozen=True)
class _Copy:
    """A module where Odoo can find it: at `folder`, which is or leads to `real`."""

    folder: str
    real: str
    module: Module
    via: frozenset[str] = frozenset()  # the links on the way

    @property
    def name(self) -> str:
        return self.folder.rpartition("/")[2]


class _Whole:
    """One commit with its submodules."""

    def __init__(self, commit: Commit) -> None:
        self.repository, self.end = commit.repository, time.monotonic() + COMMIT_SECONDS
        self.largest_mb = int(settings_value("source.largest_manifest_mb"))
        self.problems: list[CommitProblem] = []
        self.places: list[dict[str, Any]] = []
        self.waits = False
        self.main = self._ask(self.repository, commit.number)
        self.inner: dict[str, Contents] = {}
        known = repositories(self.repository.project_id)
        for submodule in self.main.submodules:
            self._submodule(submodule, known)

    def _ask(self, repository: Repository, number: str, **how: Any) -> Contents:
        seconds = int(min(CALL_SECONDS, self.end - time.monotonic()))
        if seconds <= 0:
            raise GitServiceError("time")
        largest = self.largest_mb * 1024**2
        return git_client.read(
            settings.SHISO_GIT_SERVICE, repository.pk, repository.mark, number, largest, seconds,
            **how,
        )  # fmt: skip

    def _submodule(self, submodule: Submodule, known: dict[tuple[str, str], Repository]) -> None:
        try:
            main = (self.repository.host, self.repository.path)
            where = nesting.place_of(submodule.address, main)
        except AddressRefused:
            self.problems.append(problem("submodule_address", submodule.path))
            return
        found: bool | None = None
        enterprise = nesting.is_enterprise(where)
        if enterprise:
            found = False
            self.problems.append(problem("submodule_enterprise", submodule.path))
        elif repository := known.get(where):
            # Folders that a module of the main repository links to count as part of it.
            folders = tuple(sorted({
                link.to for link in self.main.links
                if link.inside and link.submodule == submodule.path
            }))  # fmt: skip
            try:
                self.inner[submodule.path] = self._ask(
                    repository, submodule.commit, on_branch=True, folders=folders
                )
                found = True
            except GitServiceError as error:
                if error.reason not in GONE:
                    raise
                found = None if error.reason == "no_copy" else False
        self.waits = self.waits or not (found or enterprise)
        self.places.append(
            {"path": submodule.path, "host": where[0], "place": where[1],
             "commit": submodule.commit, "found": found}
        )  # fmt: skip

    def joined(self) -> tuple[list[CommitModule], list[dict[str, Any]], list[CommitProblem]]:
        copies = list(self._loaded())
        modules, first = [], dict[str, str]()
        for position, copy in enumerate(copies):
            hidden = copy.name in first
            if hidden:
                about = {"name": copy.name, "first": first[copy.name]}
                self.problems.append(problem("hidden", copy.folder, **about))
            first.setdefault(copy.name, copy.folder)
            modules.append(
                CommitModule(
                    name=copy.name, position=position, hidden=hidden,
                    **asdict(copy.module) | {"folder": copy.folder},
                )
            )  # fmt: skip
        used = {copy.real for copy in copies}
        broken = {
            _join(base, one.module)
            for base, contents in (("", self.main), *self.inner.items())
            for one in contents.problems
            if one.kind.startswith("manifest")
        }
        for module, copy in zip(modules, copies, strict=True):
            module.broken = copy.real in broken
        requirements: list[Requirement] = []
        for base, contents in (("", self.main), *self.inner.items()):
            self._problems_of(base, contents, used)
            requirements += _requirements_of(base, contents, used)
        self._into_modules()
        self._lines(requirements)
        self._unnamed([one for one in modules if not one.hidden], requirements)
        if len(self.problems) > MOST_PROBLEMS:
            raise GitServiceError("contents")
        return modules, [asdict(one) for one in requirements], self.problems

    def _loaded(self) -> Iterator[_Copy]:
        """In the order in which Odoo looks: the folders of the main repository, then the
        submodules by path. A module that is reached in two ways under one name is one copy."""
        inner = {path: _copies(contents, path, []) for path, contents in self.inner.items()}
        below = [copy for copies in inner.values() for copy in copies]
        main = _copies(self.main, "", below)
        seen = set()
        for copies in (main, *(inner[path] for path in sorted(inner))):
            for copy in sorted(copies, key=lambda one: (one.folder.rpartition("/")[0], one.name)):
                dotted = any(part.startswith(".") for part in copy.folder.split("/"))
                if copy.folder and not dotted and (copy.real, copy.name) not in seen:
                    seen.add((copy.real, copy.name))
                    yield copy

    def _into_modules(self) -> None:
        """A link into a module of a submodule: which modules lie in there, the submodule's own
        reading does not tell. Within one repository the Git service names such a link."""
        for link in _ways(self.main):
            if contents := self.inner.get(link.submodule):
                folders = {module.folder for module in contents.modules} - {link.to}
                if in_module(link.to, folders):
                    self.problems.append(problem("link_nested", link.path))

    def _problems_of(self, base: str, contents: Contents, used: set[str]) -> None:
        for one in contents.problems:
            if one.module and _join(base, one.module) not in used:
                continue
            if base and one.kind.startswith("submodule_"):
                self._nested(base, one.file, "")
                continue
            file, words = _join(base, one.file), ""
            if one.count > 1:
                file = f"{file or 'the repository'} ({one.count} files)"
            elif one.line:  # a typing mistake in a manifest
                file, words = f"{file}, line {one.line}", f"{one.kind}_syntax"
            about = {"line": one.line, "mb": self.largest_mb, "lines": f"{MOST_LINES:,}"}
            self.problems.append(problem(one.kind, file, words, **about))
        if base:
            for submodule in contents.submodules:
                self._nested(base, submodule.path, submodule.address)

    def _nested(self, outer: str, inner: str, address: str) -> None:
        own = {one.path: one.address for one in self.main.submodules}
        add = nesting.to_add(self.repository.address, own.values(), own[outer], address)
        path = _join(outer, inner)
        if add == nesting.ENTERPRISE:
            self.problems.append(problem("submodule_enterprise", path))
        elif add:
            words = "submodule_nested_unknown" if add == nesting.UNREADABLE else ""
            about = {"outer": outer, "path": path, "place": add}
            self.problems.append(problem("submodule_nested", path, words, **about))

    def _lines(self, requirements: list[Requirement]) -> None:
        for one in requirements:
            for mark in one.marks:
                file = f"{one.file}, line {one.line}"
                self.problems.append(problem(f"line_{mark}", file, package=one.name))

    def _unnamed(self, modules: list[CommitModule], requirements: list[Requirement]) -> None:
        named = {normal(one.name) for one in requirements if one.name}
        needed = defaultdict(list)
        for module in modules:
            for package in module.python:
                if normal(package) not in named:
                    needed[normal(package)].append((module, package))
        for found in needed.values():
            who = few(sorted({module.name for module, _ in found}))
            about = {"modules": who, "package": found[0][1]}
            self.problems.append(problem("package_unnamed", found[0][0].folder, **about))


def _ways(contents: Contents) -> list[Link]:
    """The links where Odoo can come by when it looks for modules: not those in a module. One can
    be `inside` and still count here, when a module links to the folder it lies in."""
    modules = {module.folder for module in contents.modules}
    return [link for link in contents.links if not in_module(link.path, modules)]


def _copies(contents: Contents, base: str, inner: list[_Copy]) -> list[_Copy]:
    """The modules of a repository where they lie, and where its links lead to them, however many
    follow each other. `inner`: those of its submodules, which its links can lead to as well."""
    leading = defaultdict(list)
    for link in _ways(contents):
        leading[_join(base, link.submodule, link.to)].append(_join(base, link.path))
    found = {}
    for module in contents.modules:
        folder = _join(base, module.folder)
        found[folder] = _Copy(folder, folder, module)
    todo = [*found.values(), *inner]
    while todo:
        copy = todo.pop()
        for folder in above(copy.folder):
            for path in leading.get(folder, []):
                way = _join(path, copy.folder.removeprefix(folder).strip("/"))
                if path in copy.via or way in found:  # round in a circle
                    continue
                if len(way) > LONGEST_WAY or len(found) == MOST_COPIES:
                    raise GitServiceError("contents")
                found[way] = _Copy(way, copy.real, copy.module, copy.via | {path})
                todo.append(found[way])
    return list(found.values())


def _requirements_of(base: str, contents: Contents, used: set[str]) -> list[Requirement]:
    """Those at the top of the repository, in a module that counts, and beside one or beside a link
    to one."""
    beside = {_join(base, link.path) for link in _ways(contents)}
    places = used | {one.rpartition("/")[0] for one in used | beside} | {base}
    found = []
    for one in contents.requirements:
        file = _join(base, one.file)
        if file.rpartition("/")[0] in places:
            found.append(replace(one, file=file))
    return found
