"""The looks for new commits, which nobody starts: which repository is due, what one look does, and
which branches and commits leave the lists.

A look asks the host for its branches. Only when one of them has moved is the copy brought up to
date and the commits of that branch read from it. Every write compares the repository first: when
somebody changed or deleted it meanwhile, the answer is for something else and counts for nothing.
A key that could not be proven to be read-only is not used: from any state but "works" a look
begins with all the questions of "Verify"."""

import hashlib
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q, QuerySet
from django.utils import timezone

from base import retention
from base.configuration.values import settings_value
from source import git_client, services
from source.addresses import AddressRefused, parse
from source.git_client import Fetched, GitServiceError, OnBranch, Remote
from source.models import Branch, BranchCommit, Commit, EnvironmentBranch, Repository

ASK_SECONDS = 60  # for the list of branches, and for each part of the commits
READ_SECONDS = 600  # for all parts; what is left waits for the next look
SPARE_SECONDS = 300  # of a claim, beyond what one look may take
COMMITS_AT_ONCE = 4000  # each is at most 1.7 KB, and an answer of the Git service 8 MB
LONGEST_WAIT = timedelta(hours=1)
SAME = ("address", "public_key", "host_key", "allow_internal", "mark", "use", "state")


# These say nothing about the repository: a branch was deleted between two questions, or another
# call, such as a "Verify", ran at the same moment.
PASSING = ("branch_gone", "busy")


class NoAnswer(Exception):
    """What came out does not count, also because the repository is not what it was when the
    question went out. The next look tells."""


@dataclass(frozen=True)
class Claim:
    repository: int
    seconds: int


def _interval() -> timedelta:
    return timedelta(minutes=int(settings_value("source.check_interval_minutes")))


def next_slot(pk: int, now: datetime) -> datetime:
    """Every repository has a place of its own in the interval, spread evenly also for numbers that
    follow each other (as the re-scans of servers, `discovery/rescan.py`)."""
    interval, second = int(_interval().total_seconds()), int(now.timestamp())
    place = pk * 2654435761 % 2**32 % interval
    return datetime.fromtimestamp(second - (second - place) % interval + interval, UTC)


def _due(now: datetime) -> QuerySet[Repository]:
    free = Q(looking_until=None) | Q(looking_until__lte=now)
    due = Q(next_look_at=None) | Q(next_look_at__lte=now)  # None: verified before there were looks
    return Repository.objects.filter(free, due).exclude(state__in=Repository.NEEDS_PERSON)


def due() -> int:
    return _due(timezone.now()).count()


def claim() -> Claim | None:
    """The next repository to look at, which nobody else gets until the look has ended."""
    now = timezone.now()
    with transaction.atomic():
        rows = _due(now).select_for_update(skip_locked=True, of=("self",))
        repository = rows.order_by("next_look_at").first()
        return _claimed(repository, now) if repository else None


def claim_one(pk: int) -> Claim | None:
    """This repository, due or not; None while somebody else looks at it."""
    now = timezone.now()
    with transaction.atomic():
        repository = Repository.objects.select_for_update().get(pk=pk)
        if repository.looking_until and repository.looking_until > now:
            return None
        return _claimed(repository, now)


def _claimed(repository: Repository, now: datetime) -> Claim:
    fetch = _fetch_seconds(repository)
    seconds = fetch + 5 * services.VERIFY_SECONDS + ASK_SECONDS + READ_SECONDS
    repository.looking_until = now + timedelta(seconds=seconds + SPARE_SECONDS)
    repository.save(update_fields=["looking_until"])
    return Claim(repository.pk, seconds)


def let_go(pk: int) -> None:
    """After a look that ended without a word: its process died."""
    repository = Repository.objects.filter(pk=pk).first()
    if repository:
        _failed(repository, repository.state, "")


def look(pk: int) -> str | None:
    """The state that came out of it; None when the answer does not count."""
    repository = Repository.objects.select_related("project").filter(pk=pk).first()
    if repository is None:
        return None
    try:
        if repository.state in Repository.NEEDS_PERSON:
            raise NoAnswer
        state, offered = ("works", "")
        if repository.state != "works":
            state, offered = services.ask(repository)
            if state in PASSING:
                raise NoAnswer
        if state == "works":
            state = _read(repository)
            if state == "host_unknown" and repository.host_key:  # another one than the confirmed
                state, offered = services.ask(repository)
                if state == "works" or state in PASSING:
                    raise NoAnswer
        if state != "works":
            _failed(repository, state, offered)
        return state
    except NoAnswer:
        again = next_slot(pk, timezone.now())
        Repository.objects.filter(pk=pk).update(looking_until=None, next_look_at=again)
        return None


def _read(repository: Repository) -> str:
    """The state that came out of it. When it is "works", the rest is written already."""
    try:
        remote = services.remote_of(repository)
        if remote is None:
            return "no_key"
        service, tags = settings.SHISO_GIT_SERVICE, repository.use == Repository.Use.SUBMODULE
        listed = git_client.branches(service, repository.pk, remote, ASK_SECONDS, tags=tags)
        digest = _digest(repository, listed.commits, listed.tags)
        if digest != repository.read_digest:
            digest = _take_over(repository, remote, listed.commits, listed.tags)
    except AddressRefused:
        return "address"
    except GitServiceError as error:
        if error.reason in PASSING:
            raise NoAnswer from None
        return services.state_of(error, parse(repository.address))
    now = timezone.now()
    with _unchanged(repository) as rows:
        rows.update(
            state="works", checked_at=now, reached_at=now, failures=0, left_out=listed.left_out,
            read_digest=digest, looking_until=None, offered_host_key="",
            next_look_at=next_slot(repository.pk, now) if digest else now,
        )  # fmt: skip
    return "works"


def _failed(repository: Repository, state: str, offered: str) -> None:
    now, failures = timezone.now(), repository.failures + 1
    wait = min(_interval() * 2 ** min(failures, 10), LONGEST_WAIT)
    with _unchanged(repository) as rows:
        rows.update(
            state=state, offered_host_key=offered, checked_at=now, failures=failures,
            next_look_at=now + wait, looking_until=None,
        )  # fmt: skip


@contextmanager
def _unchanged(repository: Repository) -> Iterator[QuerySet[Repository]]:
    """The row to write to, locked, while it still is what the host was asked about."""
    with transaction.atomic():
        rows = Repository.objects.filter(pk=repository.pk)
        same = rows.filter(**{name: getattr(repository, name) for name in SAME})
        if same.select_for_update().first() is None:
            raise NoAnswer
        yield rows


def _digest(repository: Repository, commits: dict[str, str], tags: dict[str, str]) -> str:
    """All branches and tags, and the mark: a new copy has to be filled whatever the host says."""
    lines = [f"b {name} {number}" for name, number in sorted(commits.items())]
    lines += [f"t {name} {number}" for name, number in sorted(tags.items())]
    return hashlib.sha256("\n".join([repository.mark, *lines]).encode()).hexdigest()


def _fetch_seconds(repository: Repository) -> int:
    return 60 * int(settings_value("source.longest_fetch_minutes", repository.project))


def _take_over(
    repository: Repository, remote: Remote, commits: dict[str, str], tags: dict[str, str]
) -> str:
    """Bring the copy up to date, and read the commits of the branches that moved. Returns the
    digest of what is written now, or "" when the time was up before the last branch: the next look
    goes on with the others."""
    fetched = Fetched({}, 0)
    if commits:
        fetched = git_client.fetch(
            settings.SHISO_GIT_SERVICE, repository.pk, repository.mark, remote, list(commits),
            list(tags), _fetch_seconds(repository),
            int(settings_value("source.largest_repository_gb", repository.project)) * 1024**3,
        )  # fmt: skip
    known = Branch.objects.filter(repository=repository, gone_since=None)
    with _unchanged(repository):
        known.exclude(name__in=fetched.commits).update(gone_since=timezone.now())
    had = dict(known.values_list("name", "commit"))
    moved = [name for name, number in fetched.commits.items() if had.get(name) != number]
    count, end = int(settings_value("source.commits_per_branch")), time.monotonic() + READ_SECONDS
    for names in batched(moved, max(1, COMMITS_AT_ONCE // count)):
        if time.monotonic() > end:
            return ""
        _take_commits(repository, {name: fetched.commits[name] for name in names}, count)
    return _digest(repository, fetched.commits, fetched.tags)


def _take_commits(repository: Repository, newest: dict[str, str], count: int) -> None:
    known: dict[str, list[str]] = {name: [] for name in newest}
    links = BranchCommit.objects.filter(branch__repository=repository, gone=False)
    for name, number in links.filter(branch__name__in=newest).values_list(
        "branch__name", "commit__number"
    ):
        known[name].append(number)
    found = git_client.commits(
        settings.SHISO_GIT_SERVICE, repository.pk, repository.mark, known, count, ASK_SECONDS
    )
    with _unchanged(repository):
        _write(repository, newest, found)


def _write(repository: Repository, newest: dict[str, str], found: dict[str, OnBranch]) -> None:
    Branch.objects.bulk_create(
        [Branch(repository=repository, name=n, commit=c) for n, c in newest.items()],
        update_conflicts=True,
        unique_fields=["repository", "name"],
        update_fields=["commit", "gone_since"],
    )
    # The oldest first: of two in the same second the later one then has the higher id.
    seen = {one.number: one for on in found.values() for one in reversed(on.newest)}
    Commit.objects.bulk_create(
        [
            Commit(
                repository=repository, number=one.number, title=one.title, author=one.author,
                committed_at=datetime.fromtimestamp(one.at, UTC),
            )
            for one in seen.values()
        ],
        ignore_conflicts=True,
    )  # fmt: skip
    commits = Commit.objects.filter(repository=repository, number__in=seen)
    ids: dict[str, Any] = dict(commits.values_list("number", "pk"))
    branches = Branch.objects.filter(repository=repository, name__in=newest)
    for branch in branches:
        on = found[branch.name]
        BranchCommit.objects.bulk_create(
            [BranchCommit(branch=branch, commit_id=ids[one.number]) for one in on.newest],
            update_conflicts=True,
            unique_fields=["branch", "commit"],
            update_fields=["gone"],
        )
        if on.gone:
            lost = BranchCommit.objects.filter(branch=branch, commit__number__in=on.gone)
            lost.update(gone=True)


def prune_commits(*, batch_size: int = retention.BATCH_SIZE, dry_run: bool = False) -> int:
    """Branches that are gone at the host go, unless an environment uses them. Of each other one
    the newest commits stay, as many as the setting says; then the commits go that no branch
    shows. Returns how many branches and places of a commit on a branch went."""
    keep = int(settings_value("source.commits_per_branch"))
    used = EnvironmentBranch.objects.filter(branch=OuterRef("pk"))
    gone = Branch.objects.filter(~Exists(used), gone_since__isnull=False)
    if dry_run:
        count = gone.count() + BranchCommit.objects.filter(branch__in=gone).count()
    else:  # locked, so that none goes that a look has just found again; few, each has many commits
        few = max(1, batch_size // 10)
        count = retention.delete_in_batches(gone.select_for_update(), few)
    stay = Branch.objects.exclude(pk__in=gone.values("pk"))
    full = stay.annotate(links=Count("branchcommit")).filter(links__gt=keep)
    for branch, links in full.values_list("pk", "links"):
        if dry_run:
            count += links - keep
            continue
        shown = BranchCommit.objects.filter(branch=branch)
        # An author can write any date, so the date alone does not say what is on the branch.
        ranked = shown.annotate(first=Q(commit__number=F("branch__commit")))
        newest = ranked.order_by("-first", "gone", "-commit__committed_at", "-commit")[:keep]
        rest = shown.exclude(pk__in=list(newest.values_list("pk", flat=True)))
        count += retention.delete_in_batches(rest, batch_size)
    if count and not dry_run:
        retention.delete_in_batches(Commit.objects.filter(branchcommit=None), batch_size)
        detail = {"count": count, "kept": keep}
        retention.record("retention.commits_pruned", "commit", detail)
    return count
