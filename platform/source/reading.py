"""Reading what a commit holds: once, when it is the newest of a branch that an environment follows,
or when somebody opens it. It is part of a look (`source/checking.py`).

The Git service reads each repository alone; here the submodules join the main repository's folders,
as they will on the server. A commit whose submodule is no repository of the project, or not
fetched, waits; it is read again when a repository of the project is added, changed or fetched."""

import json
import logging
import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from itertools import islice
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
from source.commit_problems import (
    MOST_NAMED,
    ODOO_BRINGS,
    few,
    problem,
    repositories,
    too_much,
    unreadable,
)
from source.git_client import Contents, GitServiceError, Link, Module, Requirement, Submodule
from source.git_service.contents import MOST_LINES as MOST_REQUIREMENTS
from source.git_service.contents import MOST_MODULES
from source.git_service.manifests import MOST_LINES
from source.git_service.number import excess
from source.git_service.rules import LARGEST_LIST, LARGEST_MESSAGE
from source.git_service.tree import MOST_LINKS, above, in_module
from source.models import Branch, Commit, CommitModule, CommitProblem, Repository

logger = logging.getLogger(__name__)

READ_SECONDS = 600  # for the commits of one look; what is left waits for the next one
COMMIT_SECONDS = 300  # for one commit with its submodules
CALL_SECONDS = 120  # for one repository of it
MOST_COPIES = 20_000  # of modules of a commit, counted through all links
# A module's folder: its column holds the characters, a row of the database's index over it 2,704
# bytes.
LONGEST_FOLDER = CommitModule._meta.get_field("folder").max_length or 0
LONGEST_WAY = 2000
MOST_PROBLEMS = 5000  # of a commit with its submodules
LONGEST_NAMED = 40  # characters of a file or module that asks for a package
# These say nothing about the commit; the next look tries again.
PASSING = ("busy", "service", "no_copy")
# These may go better another time: Git or the reader was ended, the answer did not fit, SHISO
# failed. "error" is SHISO's own, of no service.
RETRIED = ("time", "failed", "misfit", "error")
# When to try again; then no more, so that a hostile commit holds no lane for ever.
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
    # All are held until the last is read, without what a reading makes anew.
    waiting = due.filter(state="reading").defer("submodules", "requirements")
    for commit in list(waiting.order_by("asked_at", "pk")):
        if time.monotonic() > end - COMMIT_SECONDS:
            break
        _read(commit)
    return not due.filter(state="reading").exists()


def shown_state(commit: Commit) -> str:
    """Nothing is being read from a repository that does not work."""
    stuck = commit.state == "reading" and commit.repository.state != "works"
    return "unread" if stuck else commit.state


def _read(commit: Commit) -> None:
    """Whatever goes wrong with one commit is a try of it, and holds no other one up."""
    try:
        found = _Whole(commit)
        modules, requirements, problems = found.joined()
        state = "waiting" if found.waits else "ready"
        state = "problems" if any(one.stops for one in problems) else state
        read = {"state": state, "submodules": found.places, "requirements": requirements}
        _store(commit, modules, problems, read | {"tries": 0, "retry_at": None})
    except GitServiceError as error:
        if error.reason not in PASSING:
            _give_up(commit, error.reason)
    except Exception as error:
        # Its text may hold what stands in the commit.
        logger.error("commit %s could not be read: %s", commit.pk, type(error).__name__)
        _give_up(commit, "error")


def _give_up(commit: Commit, reason: str) -> None:
    tries, retry_at = commit.tries, None
    if reason in RETRIED and tries < len(RETRY_AFTER):
        tries, retry_at = tries + 1, timezone.now() + RETRY_AFTER[tries]
    read = {"state": "problems", "submodules": [], "requirements": []}
    problems = [unreadable(reason, retry_at is not None)]
    _store(commit, [], problems, read | {"tries": tries, "retry_at": retry_at})


def _store(
    commit: Commit,
    modules: list[CommitModule],
    problems: list[CommitProblem],
    read: dict[str, Any],
) -> None:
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
        same.update(**read)


def _join(*parts: str) -> str:
    return "/".join(part for part in parts if part)


def normal(package: str) -> str:
    """The name of a Python package as pip compares it, without a version behind it."""
    name = re.match(r"[A-Za-z0-9._-]*", package)
    return re.sub(r"[-_.]+", "-", name[0] if name else "").strip("-").lower()


def packages(commit: Commit) -> list[dict[str, str]]:
    """The Python packages a commit asks for: each with its version rule, and by which files and
    modules."""
    named, files = _Normal(), dict[tuple[str, str], tuple[str, list[str]]]()
    for one in commit.requirements:
        if one["name"]:
            rule = one["rule"] + (f"; {one['condition']}" if one["condition"] else "")
            _, who = files.setdefault((named[one["name"]], rule), (one["name"], []))
            who.append(one["file"])
    named_in_files = {name for name, _ in files}
    needed: dict[str, tuple[str, dict[str, None]]] = {}  # each module once
    for module in commit.modules.all():
        for package in [] if module.hidden else module.python:
            needed.setdefault(named[package], (package, {}))[1][module.name] = None
    for name, (package, _) in needed.items():
        if name not in named_in_files:
            shown = re.match(r"[A-Za-z0-9._-]+", package)
            files[(name, "")] = (shown[0] if shown else package, [])
    # A package can have very many rules: what its modules add to each is worked out once.
    modules = {name: (list(islice(who, MOST_NAMED)), len(who)) for name, (_, who) in needed.items()}
    rows = []
    for (name, rule), (package, who) in sorted(files.items()):
        listed, (first, count) = list(dict.fromkeys(who)), modules.get(name, ([], 0))
        named_first = [_short(one) for one in [*listed, *first][:MOST_NAMED]]
        asked_by = few(named_first, len(listed) + count)
        rows.append({"package": package, "rule": rule, "asked_by": asked_by})
    return rows


def _short(name: str) -> str:
    return name if len(name) <= LONGEST_NAMED else f"{name[: LONGEST_NAMED - 1]}\u2026"


class _Normal(dict[str, str]):
    """`normal` of each name, worked out once: a commit can name the same ones very often."""

    def __missing__(self, package: str) -> str:
        self[package] = name = normal(package)
        return name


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
        # Of all answers together, each as often as it is used: what one repository may have.
        self.bytes, self.modules = LARGEST_MESSAGE, MOST_MODULES
        self.lines = MOST_REQUIREMENTS
        self.words = LARGEST_MESSAGE  # bytes of the texts of all problems together
        self.answers: dict[tuple[Any, ...], Contents | str] = {}
        # What the number of the commit counts, and the longest answer of one repository.
        self.used: list[int] = []
        self.longest = 0
        self.main = self._ask(self.repository, commit.number)
        self._count(self.main)
        self.addresses = {one.path: one.address for one in self.main.submodules}
        self.own = nesting.own_places(self.repository.address, self.addresses.values())
        self.inner: dict[str, Contents] = {}
        known = repositories(self.repository.project_id)
        for submodule in self.main.submodules:
            self._submodule(submodule, known)

    def _clock(self) -> None:
        if time.monotonic() > self.end:
            raise GitServiceError("time")

    def _count(self, contents: Contents) -> None:
        self.bytes -= contents.size
        self.modules -= len(contents.modules)
        self.lines -= len(contents.requirements)
        if min(self.bytes, self.modules, self.lines) < 0:
            raise GitServiceError("contents")
        if contents.used:
            total = self.used or [0] * len(contents.used)
            self.used = [before + more for before, more in zip(total, contents.used, strict=True)]
            self.longest = max(self.longest, contents.used[-1])

    def _too_much(self) -> None:
        """What the number would refuse, or a server: the commit is not "Ready" then."""
        if not self.used:
            return
        if not self.used[0]:
            self._add(problem("no_files", ""))
        # Each repository's list comes in an answer of its own, with a limit of its own.
        lone = [("answers", self.longest, LARGEST_LIST)] if self.longest > LARGEST_LIST else []
        for what, value, limit in [*excess(self.used), *lone][:1]:
            self._add(too_much(what, value, limit))

    def _add(self, one: CommitProblem) -> None:
        self._clock()
        self.problems.append(one)
        self.words -= len(f"{one.file}{one.text}{one.what_to_do}".encode())
        if len(self.problems) > MOST_PROBLEMS or self.words < 0:
            raise GitServiceError("contents")

    def _ask_once(self, repository: Repository, number: str, folders: tuple[str, ...]) -> Contents:
        """Of a submodule, however many paths the commit has it at."""
        key = (repository.pk, number, folders)
        if key not in self.answers:
            try:
                self.answers[key] = self._ask(repository, number, on_branch=True, folders=folders)
            except GitServiceError as error:
                if error.reason not in GONE:
                    raise
                self.answers[key] = error.reason
        answer = self.answers[key]
        if isinstance(answer, str):
            raise GitServiceError(answer)
        self._count(answer)
        return answer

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
            self._add(problem("submodule_address", submodule.path))
            return
        self._clock()
        found: bool | None = None
        enterprise = nesting.is_enterprise(where)
        if enterprise:
            found = False
            self._add(problem("submodule_enterprise", submodule.path))
        elif repository := known.get(where):
            # Folders that a module of the main repository links to count as part of it.
            folders = tuple(sorted({
                link.to for link in self.main.links
                if link.inside and link.submodule == submodule.path
            }))  # fmt: skip
            try:
                self.inner[submodule.path] = self._ask_once(repository, submodule.commit, folders)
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
        modules, first, room = [], dict[str, str](), LARGEST_MESSAGE
        for position, copy in enumerate(copies):
            # Links show one module at many places, and each place is a row.
            room -= _size(copy)
            if room < 0 or position == MOST_MODULES:
                raise GitServiceError("contents")
            hidden = copy.name in first
            if hidden:
                about = {"name": copy.name, "first": first[copy.name]}
                self._add(problem("hidden", copy.folder, **about))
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
        self._too_much()
        return modules, [asdict(one) for one in requirements], self.problems

    def _loaded(self) -> Iterator[_Copy]:
        """In the order in which Odoo looks: the folders of the main repository, then the
        submodules by path. A module that is reached in two ways under one name is one copy."""
        inner, below = dict[str, list[_Copy]](), list[_Copy]()
        for path, contents in self.inner.items():
            inner[path] = _copies(contents, path, [], MOST_COPIES - len(below), self._clock)
            below += inner[path]
        main = _copies(self.main, "", below, MOST_COPIES - len(below), self._clock)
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
        modules = {
            path: {module.folder for module in contents.modules}
            for path, contents in self.inner.items()
        }
        for link in _ways(self.main):
            self._clock()
            if folders := modules.get(link.submodule):
                # Its own folder is the module it leads to; only one around it hides others.
                if any(one != link.to and one in folders for one in above(link.to)):
                    self._add(problem("link_nested", link.path))

    def _problems_of(self, base: str, contents: Contents, used: set[str]) -> None:
        for one in contents.problems:
            self._clock()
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
            self._add(problem(one.kind, file, words, **about))
        if base:
            for submodule in contents.submodules:
                self._nested(base, submodule.path, submodule.address)

    def _nested(self, outer: str, inner: str, address: str) -> None:
        self._clock()
        add = nesting.to_add(self.repository.address, self.own, self.addresses[outer], address)
        path = _join(outer, inner)
        if add == nesting.ENTERPRISE:
            self._add(problem("submodule_enterprise", path))
        elif add:
            words = "submodule_nested_unknown" if add == nesting.UNREADABLE else ""
            about = {"outer": outer, "path": path, "place": add}
            self._add(problem("submodule_nested", path, words, **about))

    def _lines(self, requirements: list[Requirement]) -> None:
        for one in requirements:
            for mark in one.marks:
                file = f"{one.file}, line {one.line}"
                self._add(problem(f"line_{mark}", file, package=one.name))

    def _unnamed(self, modules: list[CommitModule], requirements: list[Requirement]) -> None:
        names = _Normal()
        named = {names[one.name] for one in requirements if one.name}
        needed: dict[str, tuple[str, str, dict[str, None]]] = {}  # each module once
        for module in modules:
            self._clock()
            for package in module.python:
                name = names[package]
                brought = name in ODOO_BRINGS and not set("<>=!~").intersection(package)
                if name not in named and not brought:
                    needed.setdefault(name, (module.folder, package, {}))[2][module.name] = None
        for folder, package, asking in needed.values():
            about = {"modules": few(sorted(asking)), "package": package}
            self._add(problem("package_unnamed", folder, **about))


def _ways(contents: Contents) -> list[Link]:
    """The links where Odoo can come by when it looks for modules: not those in a module. One can
    be `inside` and still count here, when a module links to the folder it lies in."""
    modules = {module.folder for module in contents.modules}
    return [link for link in contents.links if not in_module(link.path, modules)]


def _size(copy: _Copy) -> int:
    """Bytes of its row as JSON, as the Git service counts one."""
    row = vars(copy.module) | {"folder": copy.folder, "name": copy.name}
    return len(json.dumps(row, ensure_ascii=False).encode())


def _copies(
    contents: Contents, base: str, inner: list[_Copy], most: int, clock: Callable[[], None]
) -> list[_Copy]:
    """The modules of a repository where they lie, and where its links lead to them, however many
    follow each other. `inner`: those of its submodules, which its links can lead to as well."""
    leading = defaultdict(list)
    for link in _ways(contents):
        leading[_join(base, link.submodule, link.to)].append(_join(base, link.path))
    found: dict[str, _Copy] = {}

    def keep(copy: _Copy) -> None:
        # As many links on a way as Linux follows; a longer one Odoo cannot open either.
        longer = len(copy.folder) > LONGEST_FOLDER or len(copy.folder.encode()) > LONGEST_WAY
        if longer or len(copy.via) > MOST_LINKS or len(found) >= most:
            raise GitServiceError("contents")
        found[copy.folder] = copy

    for module in contents.modules:
        folder = _join(base, module.folder)
        keep(_Copy(folder, folder, module))
    todo = [*found.values(), *inner]
    while todo:
        clock()
        copy = todo.pop()
        for folder in above(copy.folder):
            for path in leading.get(folder, []):
                way = _join(path, copy.folder.removeprefix(folder).strip("/"))
                if path in copy.via or way in found:  # round in a circle
                    continue
                keep(_Copy(way, copy.real, copy.module, copy.via | {path}))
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
