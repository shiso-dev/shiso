"""The same ends on SHISO's side: the answer of the Git service, the joining of submodules, and a
commit that goes wrong, which costs that commit a try and no other one anything."""

import json
import random
import re
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world  # noqa: F401
from source import checking, commit_problems, git_client, reading, submodules
from source.addresses import AddressRefused
from source.git_client import GitServiceError, Link, Requirement, Submodule
from source.models import Commit, CommitModule, CommitProblem, Repository
from source.tests.checking_helpers import git, number, working  # noqa: F401
from source.tests.repository_helpers import api_of, names  # noqa: F401
from source.tests.test_reading_commits import (  # noqa: F401
    SUB,
    _roles,
    contents,
    holds,
    module,
)

pytestmark = pytest.mark.django_db
NOTHING: dict[str, list[Any]] = {
    "modules": [], "links": [], "submodules": [], "requirements": [], "problems": [],
    "used": [1] * 6,
}  # fmt: skip


def answered(**parts: Any) -> Any:
    return git_client._contents(json.dumps(NOTHING | parts).encode())


def reason_of(**parts: Any) -> str:
    with pytest.raises(GitServiceError) as error:
        answered(**parts)
    return error.value.reason


def asking(repository: Repository, name: str) -> Commit:
    return Commit.objects.create(
        repository=repository, number=number(name), committed_at=timezone.now(),
        state="reading", asked_at=timezone.now(),
    )  # fmt: skip


@pytest.fixture
def repository(world: Any, holds: Any) -> Repository:  # noqa: F811
    repository = working(world.a1)
    checking.look(repository.pk)
    repository.refresh_from_db()
    return repository


def told(commit: Commit) -> list[str]:
    return [one.text for one in CommitProblem.objects.filter(commit=commit)]


# --- the answer ---


def test_an_answer_that_does_not_fit_has_a_reason_of_its_own() -> None:
    assert reason_of(modules=[{"folder": "x"}]) == "misfit"
    lfs = {"kind": "lfs", "file": "a", "module": "", "count": 1, "line": 3}
    assert reason_of(problems=[lfs]) == "misfit"


def test_the_requirements_of_a_folder_of_the_longest_name_fit() -> None:
    folder = "/".join(["d" * 100] * 4) + "/" + "m" * 96  # 500 characters
    line = {"line": 1, "name": "a", "rule": "==1", "condition": "", "marks": []}
    found = answered(requirements=[line | {"file": f"{folder}/requirements.txt"}])
    assert len(found.requirements) == 1
    assert reason_of(requirements=[line | {"file": f"{folder}x/requirements.txt"}]) == "misfit"
    assert reason_of(requirements=[line | {"file": "a/other.txt"}]) == "misfit"


def test_an_answer_names_at_most_200_submodules() -> None:
    one = {"path": "s", "address": "../b", "commit": "c" * 40}
    assert len(answered(submodules=[one] * 200).submodules) == 200
    assert reason_of(submodules=[one] * 201) == "contents"


# --- a commit that goes wrong ---


@pytest.mark.parametrize("reason", ["failed", "misfit", "time"])
def test_a_try_that_may_go_better_is_made_again_and_not_for_ever(
    repository: Repository,
    holds: Any,  # noqa: F811
    reason: str,
) -> None:
    holds[number("x")] = reason
    commit = asking(repository, "x")
    for tries in range(1, len(reading.RETRY_AFTER) + 1):
        assert reading.read_due(repository)
        commit.refresh_from_db()
        assert (commit.state, commit.tries) == ("problems", tries)
        Commit.objects.filter(pk=commit.pk).update(retry_at=timezone.now() - timedelta(seconds=1))
    reading.read_due(repository)
    commit.refresh_from_db()
    assert commit.retry_at is None and told(commit)


def test_an_error_costs_its_commit_a_try_and_the_next_one_nothing(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    def broken() -> None:
        raise RuntimeError("a text of the commit")

    holds["during"] = broken
    first, second = asking(repository, "x"), asking(repository, "y")
    assert reading.read_due(repository)
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.state, first.tries, second.state) == ("problems", 1, "ready")
    assert told(first) == ["SHISO cannot read this commit. SHISO failed while reading it."]


def test_a_path_too_long_to_store_is_a_named_problem_and_blocks_nothing(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    pool = random.Random(1)
    long, longer = ("".join(chr(pool.randrange(0x20000, 0x2A000)) for _ in range(n))
                    for n in (490, 500))  # fmt: skip
    holds[number("x")] = contents(
        modules=[module(f".f/{long}")], links=[Link(longer, "", ".f", False)]
    )
    first, second = asking(repository, "x"), asking(repository, "y")
    assert reading.read_due(repository)
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.state, second.state) == ("problems", "ready")
    assert "more files or modules" in told(first)[0]


# --- submodules ---


def test_nested_submodules_cost_no_look_at_all_the_others_each(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    me = f"https://{repository.host}/{repository.path}"
    inner, outer = number("in"), number("out")
    many = [Submodule(f"n{i}", "../b", "c" * 40) for i in range(5000)]
    holds[inner] = contents(submodules=many)
    holds[outer] = contents(submodules=[Submodule("a", me, inner), *many])
    commit = asking(repository, "out")
    before = time.process_time()
    reading.read_due(repository)
    spent = time.process_time() - before
    print("nested 5000 x 5000:", round(spent, 2), "s")
    assert spent < 1
    commit.refresh_from_db()
    assert commit.state == "waiting"


def heavy(world: Any, holds: Any, repository: Repository, places: int, **part: Any) -> Commit:  # noqa: F811
    working(world.a1, address=SUB, use="submodule")
    holds[number("sub")] = contents(**part)
    paths = [Submodule(f"s{i}", SUB, number("sub")) for i in range(places)]
    holds[number("x")] = contents(submodules=paths)
    return asking(repository, "x")


def test_a_commit_of_one_submodule_at_many_places_is_asked_once_and_counted_each_time(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    repository: Repository,
) -> None:
    many = [module(f"m{i}") for i in range(800)]
    commit = heavy(world, holds, repository, 8, modules=many)
    before = time.process_time()
    reading.read_due(repository)
    assert time.process_time() - before < 5
    assert [one[1] for one in holds["asked"]].count(number("sub")) == 1
    commit.refresh_from_db()
    assert commit.state == "problems" and not CommitModule.objects.filter(commit=commit).exists()


def test_the_bytes_of_all_answers_count_together(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    repository: Repository,
) -> None:
    commit = heavy(world, holds, repository, 3, modules=[module("m")], size=3 * 1024**2)
    reading.read_due(repository)
    commit.refresh_from_db()
    assert commit.state == "problems" and "more files or modules" in told(commit)[0]


def test_copies_through_links_count_for_the_whole_commit(
    repository: Repository,
    holds: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    links = [Link(f"l{i}", "", "a", False) for i in range(5)]
    holds[number("x")] = contents(modules=[module("a/m")], links=links)
    monkeypatch.setattr(reading, "MOST_COPIES", 3)
    commit = asking(repository, "x")
    reading.read_due(repository)
    commit.refresh_from_db()
    assert commit.state == "problems"


def test_a_way_through_more_links_than_linux_follows_ends(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    links = [Link("d000/l", "", "base", False)]
    links += [Link(f"d{i:03d}/l", "", f"d{i - 1:03d}", False) for i in range(1, 300)]
    holds[number("x")] = contents(modules=[module(f"base/m{i}") for i in range(20)], links=links)
    commit = asking(repository, "x")
    before = time.process_time()
    reading.read_due(repository)
    assert time.process_time() - before < 5
    commit.refresh_from_db()
    assert commit.state == "problems"


@pytest.mark.parametrize("part", ["lines", "rows"])
def test_what_a_commit_shows_has_an_end_also_when_it_comes_again_and_again(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    repository: Repository,
    part: str,
) -> None:
    if part == "lines":
        lines = [Requirement("requirements.txt", n, "a", "==1", "", []) for n in range(2000)]
        commit = heavy(world, holds, repository, 3, requirements=lines)
    else:
        links = [Link(f"l{i}/x{i}", "", "a/m", False) for i in range(6000)]
        holds[number("x")] = contents(modules=[module("a/m")], links=links)
        commit = asking(repository, "x")
    reading.read_due(repository)
    commit.refresh_from_db()
    assert commit.state == "problems" and "more files or modules" in told(commit)[0]


def test_the_packages_of_many_modules_are_listed_at_once(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    lines = [Requirement("requirements.txt", n, f"r{n}", "==1", "", []) for n in range(5000)]
    holds[number("x")] = contents(
        modules=[module(f"m{i}", python=[f"p{i}-{n}" for n in range(10)]) for i in range(400)],
        requirements=lines,
    )
    commit = asking(repository, "x")
    reading.read_due(repository)
    before = time.process_time()
    assert len(reading.packages(Commit.objects.get(pk=commit.pk))) == 9000
    assert time.process_time() - before < 2


@pytest.mark.parametrize(
    "address",
    [
        "https://github.com/x/../odoo/enterprise",
        "https://github.com/odoo/./enterprise",
        "https://github.com/x/%2e%2e/odoo/enterprise",
        "../../%6fdoo/enterprise",
    ],
)
def test_an_address_that_can_be_spelt_another_way_is_refused(address: str) -> None:
    with pytest.raises(AddressRefused):
        submodules.place_of(address, ("github.com", "acme/addons"))


def test_a_folder_longer_than_its_column_is_named_at_once(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    """Under the limit in bytes, over the limit in characters."""
    links = [Link("p/" + "q" * 498, "", ".f", False), Link("r" * 500, "", "p", False)]
    holds[number("x")] = contents(modules=[module(".f/" + "m" * 490)], links=links)
    first, second = asking(repository, "x"), asking(repository, "y")
    assert reading.read_due(repository)
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.state, first.tries, second.state) == ("problems", 0, "ready")
    assert "more files or modules" in told(first)[0]


def linked(holds: Any, repository: Repository, places: int, long: int, **needs: Any) -> Commit:  # noqa: F811
    """One module at many places, each a link with a long name."""
    links = [Link(f"l{i:0{long - 1}d}", "", "a/m", False) for i in range(places)]
    holds[number("x")] = contents(modules=[module("a/m", **needs)], links=links)
    commit = asking(repository, "x")
    reading.read_due(repository)
    commit.refresh_from_db()
    return commit


def test_a_package_names_a_few_of_the_modules_that_ask_for_it(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    commit = linked(holds, repository, 1500, 200, python=[str(n) for n in range(500)])
    assert commit.state == "ready"
    page = api_of("boss").get(f"/api/v1/models/source.commit/{commit.pk}")
    assert len(page.content) < 10 * 1024**2
    asked = page.json()["python_packages"]
    assert len(asked) == 500 and asked[0]["asked_by"].endswith(
        "and 1496 more"
    )  # and the module itself


def test_module_rows_count_as_they_are_written(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    names_ = ["a"] * 500
    commit = linked(holds, repository, 4900, 5, depends=names_, python=names_, system=names_)
    assert commit.state == "problems" and "more files or modules" in told(commit)[0]


def test_the_texts_of_problems_have_an_end_together(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    repository: Repository,
) -> None:
    working(world.a1, address=SUB, use="submodule")
    inner = [Submodule(f"n{i:03d}" + "n" * 490, f"../{'r' * 490}", "c" * 40) for i in range(199)]
    holds[number("sub")] = contents(submodules=inner)
    paths = [Submodule(f"s{i:02d}" + "s" * 400, SUB, number("sub")) for i in range(25)]
    holds[number("x")] = contents(submodules=paths)
    commit = asking(repository, "x")
    reading.read_due(repository)
    commit.refresh_from_db()
    assert commit.state == "problems" and "more files or modules" in told(commit)[0]


def test_a_package_name_is_worked_out_once(
    repository: Repository,
    holds: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worked, real = list[str](), reading.normal

    def counted(name: str) -> str:
        worked.append(name)
        return real(name)

    monkeypatch.setattr(reading, "normal", counted)
    commit = linked(holds, repository, 100, 5, python=[f"p{n}" for n in range(50)])
    assert len(worked) == 50
    worked.clear()
    reading.packages(commit)
    assert len(worked) == 50


# The cases that the server's job holds to as well.
@pytest.mark.parametrize(
    "address",
    ["../x//../y", "../../odoo/enterprise//..", "../x/../y", "../x/./y", "./x//y", "../web//"],
)
def test_a_relative_address_goes_down_only_after_it_went_up(address: str) -> None:
    with pytest.raises(AddressRefused):
        submodules.place_of(address, ("git.example.com", "org/main"))


@pytest.mark.parametrize(
    ("address", "path"),
    [(".././../other/web/", "other/web"), ("./web.git", "org/main/web"), ("../web/", "org/web")],
)
def test_a_relative_address_may_go_up_in_steps_and_end_with_a_slash(
    address: str, path: str
) -> None:
    where = ("git.example.com", path)
    assert submodules.place_of(address, ("git.example.com", "org/main")) == where


def _memory(name: str) -> int:
    status = Path("/proc/self/status").read_text()
    found = re.search(rf"{name}:\s+(\d+)", status)
    assert found
    return int(found[1]) // 1024


def test_the_largest_commit_that_is_read_has_a_known_cost(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    """As many modules and as long an answer as are taken."""
    names_ = [f"name_{n:03d}" for n in range(40)]
    rows = [
        {"folder": f"m{i}", "manifest": "__manifest__.py", "version": "18.0.1.0.0",
         "licence": "LGPL-3", "depends": names_, "python": [], "system": names_[:20]}
        for i in range(5000)
    ]  # fmt: skip
    commit = asking(repository, "x")
    Path("/proc/self/clear_refs").write_text("5")  # the peak begins again at what is used now
    before, started = _memory("VmRSS"), time.process_time()
    holds[number("x")] = answered(modules=rows)
    reading.read_due(repository)
    grown, spent = _memory("VmHWM") - before, time.process_time() - started
    commit.refresh_from_db()
    assert commit.state == "ready"
    api = api_of("boss")
    started = time.process_time()
    page = api.get(f"/api/v1/models/source.commit/{commit.pk}")
    shown = time.process_time() - started
    size = len(page.content) / 1024**2
    print(f"worker +{grown} MB, {spent:.1f} s; page {size:.1f} MB, {shown:.1f} s")
    assert page.status_code == 200
    assert grown < 200 and spent < 30 and shown < 60


def test_a_package_that_is_spelt_many_ways_is_listed_at_once(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    links = [Link(f"l{i}", "", "a/m", False) for i in range(1600)]
    holds[number("x")] = contents(
        modules=[module("a/m", python=[f"a>{n}" for n in range(500)])],
        links=links,
        requirements=[
            Requirement("requirements.txt", n, "a", f"=={n}", "", []) for n in range(5000)
        ],
    )
    commit = asking(repository, "x")
    reading.read_due(repository)
    commit = Commit.objects.get(pk=commit.pk)
    assert commit.state == "ready"
    before = time.process_time()
    rows = reading.packages(commit)
    assert time.process_time() - before < 5
    assert len(rows) == 5000 and rows[0]["asked_by"].endswith("and 1597 more")


def test_long_names_do_not_fill_the_table_of_packages(
    repository: Repository,
    holds: Any,  # noqa: F811
) -> None:
    packages_ = [f"r{n}" for n in range(5000)]
    holds[number("x")] = contents(
        modules=[module("\U00020000" * 499 + str(i), python=packages_) for i in range(5)],
        requirements=[
            Requirement("requirements.txt", n, one, "==1", "", [])
            for n, one in enumerate(packages_)
        ],
    )
    commit = asking(repository, "x")
    reading.read_due(repository)
    rows = reading.packages(Commit.objects.get(pk=commit.pk))
    assert len(json.dumps(rows, ensure_ascii=False).encode()) < 10 * 1024**2
    assert len(rows) == 5000 and rows[0]["asked_by"].endswith("and 1 more")


def test_the_commits_that_wait_to_be_read_come_without_their_lines(
    repository: Repository,
    holds: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    left_out = list[set[str]]()
    real = reading._read

    def seen(commit: Commit) -> None:
        left_out.append(commit.get_deferred_fields())
        real(commit)

    monkeypatch.setattr(reading, "_read", seen)
    asking(repository, "x")
    assert reading.read_due(repository)
    assert left_out == [{"submodules", "requirements"}]


def test_the_largest_commit_is_told_in_a_number_of_files() -> None:
    assert "150,000 files" in commit_problems.UNREADABLE["contents"][1]


# Cases for the server's vectors of submodule addresses.
@pytest.mark.parametrize(
    "address",
    [
        "../../-x",
        "../../+x",
        "./../+x",
        "git@git.example.com:acme/w%65b%zz",
        "https://git.example.com/acme/%",
        "https://git.example.com/acme/%FF",
        "git@git.example.com:/",
        "https://git.example.com/.git",
    ],
)
def test_an_address_that_the_server_reads_otherwise_is_refused(address: str) -> None:
    with pytest.raises(AddressRefused):
        submodules.place_of(address, ("git.example.com", "org/main"))


def test_a_short_address_with_a_scheme_in_its_path_keeps_every_part() -> None:
    where = submodules.place_of("git@" + "github.com://evil/acme/web", ("github.com", "org/main"))
    assert where == ("github.com", "evil/acme/web")
    where = submodules.place_of("git@" + "github.com://odoo/enterprise", ("github.com", "org/main"))
    assert submodules.is_enterprise(where)


def test_a_stored_address_that_is_no_longer_taken_breaks_no_page(repository: Repository) -> None:
    stored = "git@git.example.com:/"
    Repository.objects.filter(pk=repository.pk).update(address=stored)
    api = api_of("boss")
    assert api.get("/api/v1/models/source.repository/").status_code == 200
    assert api.get(f"/api/v1/models/source.repository/{repository.pk}").status_code == 200
    checking.look(repository.pk)
    repository.refresh_from_db()
    assert repository.state == "address"
