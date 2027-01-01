"""The looks for new commits, which nobody starts: which repository is due, what one look does, and
which branches and commits leave the lists.

A look asks the host for its branches. Only when one of them has moved is the copy brought up to
date and the commits of that branch read from it. Every write compares the repository first: when
somebody changed or deleted it meanwhile, the answer is for something else and counts for nothing.
A key that could not be proven to be read-only is not used: from any state but "works" a look
begins with all the questions of "Verify"."""

import hashlib
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Count, Exists, F, OuterRef, Q, QuerySet, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from base import retention
from base.configuration.values import settings_value
from source import git_client, reading, services
from source.addresses import AddressRefused, parse
from source.git_client import Fetched, GitServiceError, OnBranch, Remote
from source.models import (
    Branch,
    BranchCommit,
    Commit,
    EnvironmentBranch,
    ForgottenCopy,
    Repository,
)

ASK_SECONDS = 60  # for the list of branches, and for each part of the commits
READ_SECONDS = 600  # for all parts; what is left waits for the next look
SPARE_SECONDS = 600  # of a claim, beyond what one look may take
COMMITS_AT_ONCE = 4000  # each is at most 1.7 KB, and an answer of the Git service 8 MB
LONGEST_WAIT = timedelta(hours=1)
READ_AGAIN = timedelta(minutes=1)  # for commits that are still to be read
WRITE_QUESTION_EVERY = timedelta(days=1)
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


def interval() -> timedelta:
    return timedelta(minutes=int(settings_value("source.check_interval_minutes")))


def _every(wait: timedelta) -> str:
    if wait == timedelta(hours=1):
        return "every hour"
    minutes = wait // timedelta(minutes=1)
    return "every minute" if minutes == 1 else f"every {minutes} minutes"


def how_often(repository: Repository) -> str:
    """For the page: when the scheduled looks reach this repository."""
    if repository.state in Repository.NEEDS_PERSON:
        return "Not checked until this repository is verified"
    usual = interval()
    if repository.failures and usual < LONGEST_WAIT:  # `_failed` waits longer each time
        return f"Checked less often after failures, at least {_every(LONGEST_WAIT)}"
    return f"Checked {_every(usual)}"


def next_slot(pk: int, now: datetime) -> datetime:
    """Every repository has a place of its own in the interval, spread evenly also for numbers that
    follow each other (as the re-scans of servers, `discovery/rescan.py`)."""
    seconds, second = int(interval().total_seconds()), int(now.timestamp())
    place = pk * 2654435761 % 2**32 % seconds
    return datetime.fromtimestamp(second - (second - place) % seconds + seconds, UTC)


def _due(now: datetime) -> QuerySet[Repository]:
    free = Q(looking_until=None) | Q(looking_until__lte=now)
    due = Q(next_look_at=None) | Q(next_look_at__lte=now)  # None: verified before there were looks
    return Repository.objects.filter(free, due).exclude(state__in=Repository.NEEDS_PERSON)


def due() -> int:
    return _due(timezone.now()).count()


def _full_clients(now: datetime) -> list[int]:
    """Who has as many looks running as one client may. A deleted repository's look runs on."""
    looks = Repository.objects.filter(looking_until__gt=now)
    deleted = ForgottenCopy.objects.filter(until__gt=now)
    running = Counter(looks.values_list("project__client", flat=True))
    running.update(c for c in deleted.values_list("client", flat=True) if c is not None)
    most = int(settings_value("source.fetches_per_client"))
    return [client for client, count in running.items() if count >= most]


def claim() -> Claim | None:
    """The next repository to look at, which nobody else gets until the look has ended."""
    now = timezone.now()
    with transaction.atomic():
        with connection.cursor() as cursor:  # one at a time, or two could take the last place
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('source.claim'))")
        free = _due(now).exclude(project__client__in=_full_clients(now))
        rows = free.select_for_update(skip_locked=True, of=("self",))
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
    seconds += reading.READ_SECONDS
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
        if repository.state != "works" or _write_question_due(repository):
            state, offered = _asked(repository)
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


def _write_question_due(repository: Repository) -> bool:
    """A key can get the right to write after it was verified. Only SSH has a key."""
    asked = repository.write_asked_at
    if not asked or not repository.public_key:
        return False
    return asked < timezone.now() - WRITE_QUESTION_EVERY


def _asked(repository: Repository) -> tuple[str, str]:
    """All the questions of "Verify"."""
    state, offered = services.ask(repository)
    if state in PASSING:
        raise NoAnswer
    if state == "works":
        with _unchanged(repository) as rows:
            rows.update(write_asked_at=timezone.now())
    return state, offered


def _read(repository: Repository) -> str:
    """The state that came out of it. When it is "works", the rest is written already."""
    try:
        remote = services.remote_of(repository)
        if remote is None:
            return "no_key"
        service, tags = settings.SHISO_GIT_SERVICE, repository.use == Repository.Use.SUBMODULE
        listed = git_client.branches(service, repository.pk, remote, ASK_SECONDS, tags=tags)
        if services.too_many_branches(listed):  # before anything is fetched
            return "branches"
        digest = _digest(repository, listed.commits, listed.tags)
        if digest != repository.read_digest:
            digest = _take_over(repository, remote, listed.commits, listed.tags)
            if repository.use == Repository.Use.SUBMODULE:
                reading.ask_again(repository.project_id)
        done = reading.read_due(repository)
    except AddressRefused:
        return "address"
    except GitServiceError as error:
        if error.reason in PASSING:
            raise NoAnswer from None
        return services.state_of(error, parse(repository.address))
    now = timezone.now()
    again = next_slot(repository.pk, now) if digest else now
    if not done:
        again = min(again, now + READ_AGAIN)
    with _unchanged(repository) as rows:
        rows.update(
            state="works", checked_at=now, reached_at=now, failures=0, left_out=listed.left_out,
            read_digest=digest, looking_until=None, offered_host_key="",
            write_asked_at=Coalesce("write_asked_at", Value(now)),
            next_look_at=again,
        )  # fmt: skip
    return "works"


def _failed(repository: Repository, state: str, offered: str) -> None:
    now, failures = timezone.now(), repository.failures + 1
    wait = min(interval() * 2 ** min(failures, 10), LONGEST_WAIT)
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
    _drop_gone(repository)
    had = dict(known.values_list("name", "commit"))
    moved = [name for name, number in fetched.commits.items() if had.get(name) != number]
    count, end = int(settings_value("source.commits_per_branch")), time.monotonic() + READ_SECONDS
    whole = True
    for names in batched(moved, max(1, COMMITS_AT_ONCE // count)):
        if time.monotonic() > end:
            whole = False
            break
        _take_commits(repository, {name: fetched.commits[name] for name in names}, count)
    if moved:  # not left to the daily prune: a host can bring new commits at every look
        loose = Commit.objects.filter(repository=repository, branchcommit=None)
        retention.delete_in_batches(loose, retention.BATCH_SIZE)
    return _digest(repository, fetched.commits, fetched.tags) if whole else ""


def _drop_gone(repository: Repository) -> None:
    """A host can change all its names at every look: of the gone branches the latest stay, as
    many as a repository may have branches, and those an environment uses."""
    used = EnvironmentBranch.objects.filter(branch=OuterRef("pk"))
    gone = Branch.objects.filter(~Exists(used), repository=repository, gone_since__isnull=False)
    latest = gone.order_by("-gone_since", "-pk").values_list("pk", flat=True)
    rest = gone.exclude(pk__in=list(latest[: int(settings_value("source.most_branches"))]))
    retention.delete_in_batches(rest.select_for_update(), retention.BATCH_SIZE // 10)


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
        written = Branch.objects.filter(repository=repository, name__in=newest)
        _trim(written, count)  # a force push at each look would pile them up until the prune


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


def _trim(
    branches: QuerySet[Branch],
    keep: int,
    *,
    batch_size: int = retention.BATCH_SIZE,
    dry_run: bool = False,
) -> int:
    """Of each branch the newest commits stay, `keep` of them; returns how many places went."""
    count = 0
    full = branches.annotate(links=Count("branchcommit")).filter(links__gt=keep)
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
    return count


def prune_commits(*, batch_size: int = retention.BATCH_SIZE, dry_run: bool = False) -> int:
    """Branches that are gone at the host for the days of the setting go, unless an environment
    uses them. Of each other one
    the newest commits stay, as many as the setting says; then the commits go that no branch
    shows. Returns how many branches and places of a commit on a branch went."""
    keep = int(settings_value("source.commits_per_branch"))
    used = EnvironmentBranch.objects.filter(branch=OuterRef("pk"))
    days = timedelta(days=int(settings_value("source.gone_branch_days")))
    gone = Branch.objects.filter(~Exists(used), gone_since__lt=timezone.now() - days)
    if dry_run:
        count = gone.count() + BranchCommit.objects.filter(branch__in=gone).count()
    else:  # locked, so that none goes that a look has just found again; few, each has many commits
        few = max(1, batch_size // 10)
        count = retention.delete_in_batches(gone.select_for_update(), few)
    stay = Branch.objects.exclude(pk__in=gone.values("pk"))
    count += _trim(stay, keep, batch_size=batch_size, dry_run=dry_run)
    if not dry_run:  # also when a look has taken the branches away
        retention.delete_in_batches(Commit.objects.filter(branchcommit=None), batch_size)
    if count and not dry_run:
        detail = {"count": count, "kept": keep}
        retention.record("retention.commits_pruned", "commit", detail)
    return count
