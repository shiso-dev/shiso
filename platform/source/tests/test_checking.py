"""The look at a repository that nobody asked for: what it writes, when, and when it writes
nothing."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.audit.models import AuditEvent
from base.configuration.models import Setting, SettingValue
from base.tenancy.models import Environment
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source import checking, services
from source.models import (
    Branch,
    BranchCommit,
    Commit,
    EnvironmentBranch,
    ForgottenCopy,
    Repository,
)
from source.models.repository import new_mark
from source.tests.checking_helpers import git, number, working  # noqa: F401
from source.tests.repository_helpers import names  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _roles(names: Any) -> None:  # noqa: F811
    ensure_roles()


def on(repository: Repository, branch: str = "main", gone: bool = False) -> list[str]:
    """The titles on a branch, the newest first."""
    links = BranchCommit.objects.filter(
        branch__repository=repository, branch__name=branch, gone=gone
    ).order_by("-commit__committed_at")
    return [title.removeprefix("Title ") for title in links.values_list("commit__title", flat=True)]


def look(repository: Repository) -> Repository:
    checking.look(repository.pk)
    repository.refresh_from_db()
    return repository


def test_a_push_shows_as_a_new_commit(world: Any, git: Any) -> None:  # noqa: F811
    repository = look(working(world.a1))
    assert on(repository) == ["one"]
    assert repository.reached_at and repository.state == "works" and repository.failures == 0
    git.branches = {"main": ["two", "one"], "dev": ["three", "one"]}
    look(repository)
    assert on(repository) == ["two", "one"] and on(repository, "dev") == ["three", "one"]
    assert Commit.objects.filter(repository=repository).count() == 3  # the shared one once
    assert Branch.objects.get(repository=repository, name="main").commit == number("two")


def test_nothing_new_is_not_fetched(world: Any, git: Any) -> None:  # noqa: F811
    repository = look(working(world.a1))
    git.asked.clear()
    look(repository)
    assert [what for what, *_ in git.asked] == ["branches"]
    repository.mark = new_mark()  # so the copy is emptied
    repository.save()
    look(repository)
    assert "fetch" in [what for what, *_ in git.asked]


def test_only_branches_that_moved_are_read_again(world: Any, git: Any) -> None:  # noqa: F811
    git.branches = {"main": ["one"], "dev": ["one"]}
    repository = look(working(world.a1))
    git.branches["dev"] = ["two", "one"]
    git.asked.clear()
    look(repository)
    assert [args for what, *args in git.asked if what == "commits"] == [[["dev"], 200]]
    assert [args[0] for what, *args in git.asked if what == "fetch"] == [["dev", "main"]]


def test_a_force_push_marks_what_it_took_away(world: Any, git: Any) -> None:  # noqa: F811
    git.branches = {"main": ["three", "two", "one"]}
    repository = look(working(world.a1))
    git.branches = {"main": ["new", "one"]}
    look(repository)
    assert on(repository) == ["new", "one"] and on(repository, gone=True) == ["three", "two"]
    git.branches = {"main": ["three", "two", "one"]}  # and back again
    look(repository)
    assert on(repository) == ["three", "two", "one"] and on(repository, gone=True) == ["new"]


def test_a_deleted_branch_is_marked_and_can_come_back(world: Any, git: Any) -> None:  # noqa: F811
    git.branches = {"main": ["one"], "dev": ["two", "one"]}
    repository = look(working(world.a1))
    dev = git.branches.pop("dev")
    look(repository)
    branch = Branch.objects.get(repository=repository, name="dev")
    assert branch.gone_since and on(repository, "dev") == ["two", "one"]
    git.branches["dev"] = dev
    look(repository)
    branch.refresh_from_db()
    assert branch.gone_since is None


def test_a_repository_without_branches_keeps_what_is_known(world: Any, git: Any) -> None:  # noqa: F811
    repository = look(working(world.a1))
    git.branches = {}
    look(repository)
    assert repository.state == "works"
    assert Branch.objects.get(repository=repository).gone_since


def test_tags_are_fetched_for_submodules_only(world: Any, git: Any) -> None:  # noqa: F811
    git.tags = {"v1": number("one")}
    look(working(world.a1))
    assert ("branches", False) in git.asked
    assert [args[1] for what, *args in git.asked if what == "fetch"] == [[]]
    git.asked.clear()
    other = look(working(world.b1, use="submodule"))
    assert [args[1] for what, *args in git.asked if what == "fetch"] == [["v1"]]
    git.asked.clear()
    git.tags["v1"] = number("moved")  # a moved tag alone is news
    look(other)
    assert [args[1] for what, *args in git.asked if what == "fetch"] == [["v1"]]


def test_how_many_names_were_left_out_is_kept(world: Any, git: Any) -> None:  # noqa: F811
    git.left_out = 3
    assert look(working(world.a1)).left_out == 3


@pytest.mark.parametrize("what", ["branches", "fetch", "commits"])
@pytest.mark.parametrize("reason", ["service", "unreachable", "time"])
def test_a_failure_keeps_what_is_known_and_waits_longer_each_time(
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
    what: str,
    reason: str,
) -> None:
    repository = look(working(world.a1))
    reached = repository.reached_at
    git.branches = {"main": ["two", "one"]}
    git.fails[what] = reason
    waits = []
    for _ in range(8):
        before = timezone.now()
        look(repository)
        assert repository.next_look_at
        waits.append(round((repository.next_look_at - before).total_seconds() / 60))
    assert waits == [4, 8, 16, 32, 60, 60, 60, 60]
    assert repository.state == reason and repository.reached_at == reached
    assert on(repository) == ["one"]
    git.fails.clear()
    look(repository)
    assert repository.state == "works" and on(repository) == ["two", "one"]
    assert repository.failures == 0


@pytest.mark.parametrize(
    ("during", "answer"),
    [("fetch", "branch_gone"), ("branches", "busy"), ("fetch", "busy"), ("commits", "busy")],
)
def test_what_passes_by_itself_is_no_failure(
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
    during: str,
    answer: str,
) -> None:
    """A branch deleted between two questions, or a "Verify" that runs at the same moment."""
    repository = look(working(world.a1))
    git.branches, git.fails = {"main": ["two", "one"], "dev": ["x"]}, {during: answer}
    look(repository)
    assert (repository.state, repository.failures) == ("works", 0) and on(repository) == ["one"]
    assert repository.next_look_at and repository.next_look_at > timezone.now()
    git.branches, git.fails = {"main": ["two", "one"]}, {}
    assert on(look(repository)) == ["two", "one"]


def test_after_a_failure_the_key_is_asked_again_whether_it_can_write(
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
) -> None:
    """A repository that nobody could verify yet must not begin to work by itself."""
    repository = working(world.a1)
    Repository.objects.filter(pk=repository.pk).update(state="unreachable")
    git.writes = True
    look(repository)
    assert repository.state == "key_writes" and checking.claim() is None
    assert "fetch" not in [what for what, *_ in git.asked]
    assert not Branch.objects.exists()


@pytest.mark.parametrize("state", ["new", "key_writes", "host_unknown", "host_changed", "no_key"])
def test_what_needs_a_person_is_not_looked_at(world: Any, git: Any, state: str) -> None:  # noqa: F811
    repository = working(world.a1)
    Repository.objects.filter(pk=repository.pk).update(state=state)
    assert checking.claim() is None
    look(repository)
    assert git.asked == [] and repository.state == state


@pytest.mark.parametrize(
    "change",
    [
        {"address": "git@other.example.com:acme/x.git"}, {"public_key": "ssh-ed25519 B"},
        {"host_key": "ssh-ed25519 B"}, {"mark": "b" * 32}, {"state": "key_writes"},
        {"use": "submodule"},
    ],
)  # fmt: skip
@pytest.mark.parametrize("during", ["branches", "fetch", "commits"])
def test_an_answer_for_what_has_changed_meanwhile_writes_nothing(
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
    during: str,
    change: dict[str, str],
) -> None:
    repository = working(world.a1)
    rows = Repository.objects.filter(pk=repository.pk)
    git.during[during] = lambda: rows.update(**change)
    look(repository)
    assert not Commit.objects.exists() and not Branch.objects.exists()
    assert repository.reached_at is None
    assert all(getattr(repository, name) == value for name, value in change.items())


@pytest.mark.parametrize("during", ["branches", "fetch", "commits"])
def test_a_repository_deleted_meanwhile_leaves_no_row_and_no_copy(
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    during: str,
) -> None:
    repository = working(world.a1)
    assert checking.claim() is not None
    git.during[during] = lambda: services.remove(None, Repository.objects.get(pk=repository.pk))
    checking.look(repository.pk)
    assert not Commit.objects.exists() and not Repository.objects.exists()
    forgotten: list[int] = []
    monkeypatch.setattr("source.git_client.forget", lambda service, pk, s: forgotten.append(pk))
    # The copy may come into being after it was removed, as long as that look could run.
    assert services.forget_copies() == 1 and forgotten == [repository.pk]
    ForgottenCopy.objects.update(until=timezone.now())
    assert services.forget_copies() == 0


def test_two_never_look_at_one_repository(world: Any, git: Any) -> None:  # noqa: F811
    first, second = working(world.a1), working(world.b1)
    claims = [checking.claim(), checking.claim()]
    assert {one.repository for one in claims if one} == {first.pk, second.pk}
    assert checking.claim() is None
    Repository.objects.filter(pk=first.pk).update(next_look_at=timezone.now())  # "Verify" ended
    assert checking.claim() is None
    checking.look(first.pk)
    Repository.objects.filter(pk=first.pk).update(next_look_at=timezone.now())
    assert (claimed := checking.claim()) and claimed.repository == first.pk
    checking.let_go(first.pk)  # its process died
    first.refresh_from_db()
    assert first.looking_until is None and first.failures == 1
    assert first.next_look_at and first.next_look_at > timezone.now()


def test_a_repository_that_was_verified_before_there_were_looks_is_due(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    Repository.objects.filter(pk=repository.pk).update(next_look_at=None)
    assert checking.due() == 1
    assert (claimed := checking.claim()) and claimed.repository == repository.pk


def test_repositories_are_spread_over_the_interval() -> None:
    now = timezone.now()
    due = [checking.next_slot(pk, now) for pk in range(1, 501)]
    assert all(now < one <= now + timedelta(minutes=2) for one in due)
    in_each = [0] * 12
    for one in due:
        in_each[int((one - now).total_seconds() / 10.0001)] += 1
    assert min(in_each) > 20 and max(in_each) < 65  # 500 in twelve parts are 42 each
    assert checking.next_slot(7, checking.next_slot(7, now)) == checking.next_slot(7, now) + (
        timedelta(minutes=2)
    )


def test_a_project_can_have_a_limit_of_its_own(world: Any, git: Any) -> None:  # noqa: F811
    limit = Setting.objects.get(key="source.largest_repository_gb")
    SettingValue.objects.create(
        setting=limit, model="tenancy.Project", record_id=str(world.a1.pk), value="3"
    )
    look(working(world.a1))
    assert [args[2] for what, *args in git.asked if what == "fetch"] == [3 * 1024**3]


def test_verify_makes_a_repository_due_and_a_person_s_state_not(world: Any, git: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    Repository.objects.filter(pk=repository.pk).update(state="new", next_look_at=None)
    assert services.verify(repository.pk) == "works"
    assert checking.claim() is not None
    git.writes = True
    assert services.verify(repository.pk) == "key_writes"
    assert checking.claim() is None


def test_old_commits_go_and_one_that_another_branch_shows_stays(world: Any, git: Any) -> None:  # noqa: F811
    old = [f"c{n:03}" for n in range(30, 0, -1)]
    git.branches = {"main": old, "dev": [old[-1]]}
    repository = look(working(world.a1))
    assert len(on(repository)) == 30
    assert checking.prune_commits(batch_size=7) == 0  # 200 are kept
    kept = Setting.objects.get(key="source.commits_per_branch")
    kept.value = "20"
    kept.save()
    assert checking.prune_commits(batch_size=7, dry_run=True) == 10 and len(on(repository)) == 30
    assert checking.prune_commits(batch_size=7) == 10
    assert on(repository) == old[:20] and on(repository, "dev") == [old[-1]]
    assert Commit.objects.count() == 21


def test_a_branch_that_is_gone_for_long_leaves(world: Any, git: Any) -> None:  # noqa: F811
    """Unless an environment uses it. The host chooses the names, so they must not pile up."""
    git.branches = {"main": ["one"], "used": ["two", "one"]}
    repository = look(working(world.a1))
    used = Branch.objects.get(repository=repository, name="used")
    environment = Environment.objects.filter(project=world.a1)[0]
    EnvironmentBranch.objects.create(environment=environment, branch=used)
    for n in range(3):
        git.branches = {"main": ["one"], **{f"b{n}-{m}": [f"c{n}-{m}", "one"] for m in range(4)}}
        look(repository)
    assert Branch.objects.count() == 14
    Branch.objects.exclude(gone_since=None).update(gone_since=timezone.now() - timedelta(days=91))
    # Eight branches, and on each of them two commits.
    assert checking.prune_commits(batch_size=7, dry_run=True) == 24
    assert Branch.objects.count() == 14
    assert checking.prune_commits(batch_size=7) == 24
    names = set(Branch.objects.values_list("name", flat=True))  # noqa: F811
    assert names == {"main", "used", "b2-0", "b2-1", "b2-2", "b2-3"}
    assert on(repository, "used") == ["two", "one"] and Commit.objects.count() == 6
    assert AuditEvent.objects.filter(action="retention.commits_pruned").count() == 1
    git.branches = {"main": ["one"], "b0-0": ["c0-0", "one"]}  # and one can come back
    assert on(look(repository), "b0-0") == ["c0-0", "one"]


def test_what_is_on_the_branch_stays_whatever_its_date_says(world: Any, git: Any) -> None:  # noqa: F811
    """The author chooses the dates: neither a commit from the year 9999 that is gone nor a newest
    one from 1970 may push the others out."""
    kept = Setting.objects.get(key="source.commits_per_branch")
    kept.value = "20"
    kept.save()
    git.branches = {"main": [f"future{n:02}" for n in range(20)]}
    repository = look(working(world.a1))
    Commit.objects.update(committed_at=timezone.now() + timedelta(days=9999))
    real = [f"r{n:02}" for n in range(20, 0, -1)]
    git.branches = {"main": real}
    look(repository)
    Commit.objects.filter(number=number(real[0])).update(
        committed_at=timezone.now() - timedelta(days=20000)
    )
    assert checking.prune_commits() == 0  # the look has taken them already
    assert set(on(repository)) == set(real) and on(repository, gone=True) == []
    git.branches = {"main": [real[0], *(f"s{n:02}" for n in range(19)), *real[1:]]}
    Branch.objects.update(commit="")  # so that it is read again
    Repository.objects.update(read_digest="")
    look(repository)
    checking.prune_commits()
    assert real[0] in on(repository) and len(on(repository)) == 20


@pytest.mark.parametrize("during", ["branches", "fetch", "commits"])
def test_another_key_of_the_host_shows_as_such(world: Any, git: Any, during: str) -> None:  # noqa: F811
    """Not as a first one that waits for a person: with both keys, as "Verify" shows it."""
    repository = look(working(world.a1))
    git.branches = {"main": ["two", "one"]}
    if during == "branches":
        git.fails = {"branches": "host_unknown"}
    else:  # from this moment on

        def another() -> None:
            git.fails = {"branches": "host_unknown", during: "host_unknown"}

        git.during = {during: another}
    look(repository)
    assert repository.state == "host_changed" and repository.looking_until is None
    assert repository.offered_host_key and repository.offered_host_key != repository.host_key
    assert on(repository) == ["one"]


def test_another_key_that_is_gone_at_the_second_question_does_not_count(
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
) -> None:
    repository = look(working(world.a1))
    assert checking.claim_one(repository.pk)
    git.branches = {"main": ["two", "one"]}
    git.fails = {"fetch": "host_unknown"}  # the list of branches comes from the known host
    assert checking.look(repository.pk) is None
    repository.refresh_from_db()
    assert repository.state == "works" and repository.looking_until is None
    assert repository.next_look_at and repository.next_look_at > timezone.now()


def test_a_certificate_that_is_not_trusted_is_tried_again(world: Any, git: Any) -> None:  # noqa: F811
    """Over HTTPS there is no key to confirm, and a certificate can be right an hour later."""
    repository = look(working(world.a1, address="https://git.example.com/acme/shop.git"))
    git.branches, git.fails = {"main": ["two", "one"]}, {"branches": "host_unknown"}
    look(repository)
    assert (repository.state, repository.offered_host_key) == ("certificate", "")
    assert "key" not in Repository.STATES[repository.state][2]
    Repository.objects.update(next_look_at=timezone.now())
    assert checking.claim()
    git.fails = {}
    assert on(look(repository)) == ["two", "one"] and repository.state == "works"
