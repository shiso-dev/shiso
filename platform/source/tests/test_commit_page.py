"""The page and the list of commits as a person reads them: what is said must be true, and what is
advised must help."""

import itertools
import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest
from django.utils import timezone

from base.tenancy.models import Environment
from base.tests.authority_helpers import world  # noqa: F401
from source import checking, reading, submodules
from source.git_client import Link, Problem, Requirement, Submodule
from source.git_service import manifests
from source.git_service.rules import REASONS
from source.models import Commit, CommitProblem, EnvironmentBranch, Repository
from source.tests.checking_helpers import git, number, working  # noqa: F401
from source.tests.repository_helpers import api_of, names  # noqa: F401
from source.tests.test_reading_commits import (
    COMMITS,
    SUB,
    SUB_COMMIT,
    _roles,  # noqa: F401
    commit_of,
    contents,
    followed,
    holds,  # noqa: F401
    module,
    read_with,
    versions,  # noqa: F401
    with_sub,
)

pytestmark = pytest.mark.django_db
SOURCE = Path(__file__).resolve().parents[1]
NESTED = json.loads((Path(__file__).parent / "nested_submodules.json").read_text())
CONNECTOR = "https://git.example.com/oca/connector.git"
PASSING = ("busy", "service", "no_copy")


BOSSES = itertools.count()


def page(commit: Commit, person: Any = None) -> dict[str, Any]:
    person = person or api_of(f"boss{next(BOSSES)}")  # a new one: the name is taken once
    row: dict[str, Any] = person.get(f"{COMMITS}{commit.pk}").json()
    return row


# --- M1: a submodule in a submodule ---


@pytest.mark.parametrize("case", NESTED["cases"], ids=lambda case: case["name"])
def test_the_rule_for_a_submodule_in_a_submodule(case: dict[str, Any]) -> None:
    own = submodules.own_places(NESTED["main"], case["main_submodules"])
    found = submodules.to_add(NESTED["main"], own, case["outer"], case["inner"])
    assert found == case["add"]


def _nested(world: Any, holds: Any, *main: Submodule) -> Commit:  # noqa: F811
    holds[SUB_COMMIT] = contents(submodules=[Submodule("lib/connector", CONNECTOR, SUB_COMMIT)])
    holds[number("connector")] = contents(modules=[module("connector_x")])
    working(world.a1, address=CONNECTOR, use="submodule")
    own = [Submodule("oca/web", SUB, SUB_COMMIT), *main]
    return read_with(world, holds, contents(submodules=own), holds[SUB_COMMIT])


def test_following_the_advice_for_a_nested_submodule_removes_the_row(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
) -> None:
    commit = _nested(world, holds)
    (problem,) = page(commit)["problems"]
    assert "git.example.com/oca/connector" in problem["text"]  # what to add
    assert "oca/web/lib/connector" in problem["text"]  # where it was found
    assert "main repository" in problem["what_to_do"]
    holds[number("one")].submodules.append(
        Submodule("oca/connector", CONNECTOR, number("connector"))
    )
    Commit.objects.filter(pk=commit.pk).update(state="reading")
    checking.look(commit.repository_id)
    row = page(commit)
    assert (row["state"], row["problems"]) == ("ready", [])
    assert [one["name"] for one in row["modules"]] == ["connector_x"]


def test_a_nested_submodule_without_a_readable_address_still_stops(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
) -> None:
    sub = contents(problems=[Problem("submodule_address", "other", "", 1, 0)])
    commit = read_with(world, holds, with_sub(), sub)
    (problem,) = page(commit)["problems"]
    assert problem["effect"] == "Stops a deploy" and "oca/web/other" in problem["file"]
    assert ".gitmodules" in problem["what_to_do"]


@pytest.mark.parametrize("nested", [False, True])
def test_odoo_enterprise_is_refused_and_never_advised_to_be_added(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    nested: bool,
) -> None:
    own = Submodule("x", "https://github.com/odoo/enterprise.git", SUB_COMMIT)
    main, sub = (
        (with_sub(), contents(submodules=[own])) if nested else (contents(submodules=[own]), None)
    )
    row = page(read_with(world, holds, main, sub))
    (problem,) = row["problems"]
    assert "Enterprise is not fetched" in problem["text"] and "Add" not in problem["what_to_do"]
    assert problem["effect"] == "Stops a deploy" and row["add_repository"] is None
    assert row["state"] == "problems"


# --- M2: nothing is said to be missing where SHISO has not looked ---


@pytest.mark.parametrize(
    ("main", "sub", "path"),
    [
        (with_sub(), "no_copy", "oca/web"),
        (with_sub(), "loose", "oca/web"),
        (contents(submodules=[Submodule("a", "../../../../x", SUB_COMMIT)]), None, "a"),
        (contents(problems=[Problem("submodule_address", "a", "", 1, 0)]), None, "a"),
        (with_sub(), contents(submodules=[Submodule("x", CONNECTOR, SUB_COMMIT)]), "oca/web/x"),
    ],
    ids=["not fetched", "on no branch", "climbs out", "no address", "nested"],
)
def test_an_unread_submodule_never_gives_no_module(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    main: Any,
    sub: Any,
    path: str,
) -> None:
    for modules, found in (([], False), ([module("shop", python=["zeep"])], True)):
        holds[number("one")] = contents(submodules=main.submodules, problems=main.problems,
                                        modules=modules)  # fmt: skip
        if sub is not None:
            holds[SUB_COMMIT] = sub
        if not found:
            working(world.a1, address=SUB, use="submodule")
            repository, _ = followed(world.a1)
        Commit.objects.filter(repository=repository).update(state="reading")
        checking.look(repository.pk)
        row = page(commit_of(repository))
        assert row["has_modules"] is found and row["has_packages"] is found
        assert row["modules_count"] == (1 if found else None)
        for note in (row["modules_note"], row["packages_note"]):
            assert note.startswith("Without ") and path in note


def test_a_commit_that_was_read_whole_has_no_such_line(world: Any, holds: Any) -> None:  # noqa: F811
    row = page(read_with(world, holds, contents(modules=[module("shop", python=["zeep"])])))
    assert (row["modules_note"], row["packages_note"]) == ("", "")
    assert row["modules_count"] == 1  # S12


def test_the_line_stands_above_the_table_that_has_rows() -> None:
    """A form draws its blocks first, so the line has to be a block before the table."""
    views = ElementTree.parse(SOURCE / "views/source_commit_views.xml")
    blocks = [one.get("name") for one in views.iter("field") if one.get("block") == "1"]
    assert blocks.index("modules_note") < blocks.index("modules")
    assert blocks.index("packages_note") < blocks.index("python_packages")


# --- M3: a typing mistake names its line ---


@pytest.mark.parametrize(
    ("data", "line"),
    [
        (b"{\n 'name': 'x',\n 'depends': ['a' 'b'] 'c': 1,\n}", 3),
        (b"{\n 'name': 'x'\n 'version': '1',\n}", 3),
        (b"{\n 'name': open('x'),\n}", 0),  # code, not a mistake
        (b"import os\n{'name': 'x'}", 0),
        (b"['a']", 0),
    ],
)
def test_the_reader_gives_the_line_of_a_typing_mistake(data: bytes, line: int) -> None:
    said = manifests.manifest(data)
    assert said["wrong"] and said.get("line", 0) == line


def test_a_typing_mistake_is_said_as_one_with_its_line(world: Any, holds: Any) -> None:  # noqa: F811
    wrong = Problem("manifest", "shop/__manifest__.py", "shop", 1, 14)
    plain = Problem("manifest", "crm/__manifest__.py", "crm", 1, 0)
    main = contents(modules=[module("shop"), module("crm")], problems=[wrong, plain])
    rows = {one["file"]: one for one in page(read_with(world, holds, main))["problems"]}
    mistake = rows["shop/__manifest__.py, line 14"]
    assert "Python cannot read the manifest" in mistake["text"] and "14" in mistake["text"]
    assert mistake["what_to_do"] == "Correct it."
    assert "not plain data" in rows["crm/__manifest__.py"]["text"]


# --- M4 ---


def test_a_commit_on_no_branch_is_named_as_the_submodules(world: Any, holds: Any) -> None:  # noqa: F811
    commit = read_with(world, holds, with_sub(), None)
    holds[SUB_COMMIT] = "loose"
    working(world.a1, address=SUB, use="submodule")
    Commit.objects.filter(pk=commit.pk).update(state="reading")
    checking.look(commit.repository_id)
    (problem,) = page(commit)["problems"]
    assert problem["text"].startswith(f"The submodule's commit {SUB_COMMIT[:7]} is on no branch")
    assert "that commit" in problem["what_to_do"]


# --- M5: one row for each thing to correct ---


def test_environments_with_one_odoo_share_a_row(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    versions: Any,  # noqa: F811
) -> None:
    modules = [module("slots"), module("old", version="", manifest="__openerp__.py")]
    commit = read_with(world, holds, contents(modules=modules))
    branch = EnvironmentBranch.objects.get().branch
    seen = [EnvironmentBranch.objects.get().environment]
    for at in range(7):
        name = f"{world.a1.name} / staging{at}"  # as an import names them
        env = Environment.objects.create(
            project=world.a1, client=world.a1.client, kind="staging", name=name
        )
        EnvironmentBranch.objects.create(environment=env, branch=branch)
        seen.append(env)
    for env in seen:
        versions[env.pk] = "19.0"
    rows = page(commit)["problems"]
    assert len(rows) == 2
    for row in rows:
        assert "Odoo 19.0" in row["text"] and "and 3 more" in row["text"]
        assert "staging0" in row["text"] and f"{world.a1.name} / " not in row["text"]
    other = next(row for row in rows if "made for Odoo 18.0" in row["text"])
    assert other["what_to_do"] == "Use the module's branch for Odoo 19.0."
    one = api_of("dev", "developer", environment=seen[1])
    texts = [row["text"] for row in page(commit, one)["problems"]]
    assert len(texts) == 2 and not any("more" in text or "staging1" in text for text in texts)


def test_without_discovery_there_is_no_remark_about_versions(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    computed = dict(Environment._computed)  # type: ignore[attr-defined]
    del computed["odoo_version"]
    commit = read_with(world, holds, contents(modules=[module("shop", version="17.0.1.0.0")]))
    monkeypatch.setattr(Environment, "_computed", computed)
    assert page(commit)["problems"] == []


# --- S1: tabs keep their places while the commit is read ---


def test_no_tab_stands_behind_one_that_can_appear() -> None:
    views = ElementTree.parse(SOURCE / "views/source_commit_views.xml")
    for book in views.iter("notebook"):
        conditional = ["invisible" in one.attrib for one in book.findall("page")]
        assert conditional == sorted(conditional)


# --- S3, S5: the state that is shown ---


@pytest.mark.parametrize("state", [one for one in Repository.STATES if one != "works"])
def test_nothing_says_reading_while_the_repository_does_not_work(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    state: str,
) -> None:
    holds[number("one")] = "service"
    repository, env = followed(world.a1)
    checking.look(repository.pk)
    Repository.objects.filter(pk=repository.pk).update(state=state)
    boss, commit = api_of("boss"), commit_of(repository)
    assert commit.state == "reading"
    assert page(commit, boss)["state_label"] == "Not read yet"
    assert boss.get(COMMITS).json()["results"][0]["state_label"] == "Not read yet"
    record = boss.get(f"/api/v1/models/tenancy.environment/{env.pk}").json()
    assert record["newest_commit_state"] == "unread"


def test_the_environment_says_the_state_of_its_newest_commit(world: Any, holds: Any) -> None:  # noqa: F811
    holds[number("one")] = contents(problems=[Problem("lfs", "x", "", 1, 0)])
    repository, env = followed(world.a1)
    checking.look(repository.pk)
    record = api_of("boss").get(f"/api/v1/models/tenancy.environment/{env.pk}").json()
    assert record["newest_commit_state"] == "problems"


# --- S4: an advice for each reason, and another try after a read that took too long ---


@pytest.mark.parametrize("reason", [one for one in REASONS if one not in PASSING])
def test_every_reason_has_words_that_fit(world: Any, holds: Any, reason: str) -> None:  # noqa: F811
    holds[number("one")] = reason
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    (problem,) = page(commit_of(repository))["problems"]
    assert problem["text"].count("this commit") <= 1 and problem["what_to_do"]
    if reason in ("contents", "answer"):
        assert "5,000" in problem["what_to_do"]
    if reason == "time":
        assert "tries again by itself" in problem["what_to_do"]


def test_a_read_that_took_too_long_is_tried_again_later_and_not_for_ever(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
) -> None:
    assert list(reading.RETRY_AFTER) == sorted(set(reading.RETRY_AFTER))
    assert reading.RETRY_AFTER[0] > timedelta()
    holds[number("one")] = "time"
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    for tried, wait in enumerate(reading.RETRY_AFTER, 1):
        checking.look(repository.pk)
        assert len(holds["asked"]) == tried  # not before its time
        commit = commit_of(repository)
        assert commit.retry_at and commit.retry_at > timezone.now() + wait - timedelta(minutes=1)
        Commit.objects.filter(pk=commit.pk).update(retry_at=timezone.now())
        checking.look(repository.pk)
        assert len(holds["asked"]) == tried + 1
    assert commit_of(repository).retry_at is None
    (problem,) = CommitProblem.objects.filter(commit=commit_of(repository))
    assert "again by itself" not in problem.what_to_do


def test_a_later_try_that_works_ends_the_trying(world: Any, holds: Any) -> None:  # noqa: F811
    holds[number("one")] = "time"
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    del holds[number("one")]
    Commit.objects.filter(repository=repository).update(retry_at=timezone.now())
    checking.look(repository.pk)
    commit = commit_of(repository)
    assert (commit.state, commit.tries, commit.retry_at) == ("ready", 0, None)


# --- S6, S7, S8, S9 ---


def test_a_broken_module_says_so_also_behind_a_link(world: Any, holds: Any) -> None:  # noqa: F811
    wrong = Problem("manifest_large", ".repos/web_x/__manifest__.py", ".repos/web_x", 1, 0)
    links = [Link("addons/web_x", "", ".repos/web_x", False)]
    main = contents(
        modules=[module(".repos/web_x"), module("good", depends=["base", "mail"])],
        links=links, problems=[wrong],
    )  # fmt: skip
    rows = {one["folder"]: one for one in page(read_with(world, holds, main))["modules"]}
    assert rows["addons/web_x"]["note"] == "Manifest cannot be read"
    assert rows["good"]["note"] == "" and rows["good"]["depends"] == "base, mail"


def test_many_files_are_named_by_their_folder_and_number(world: Any, holds: Any) -> None:  # noqa: F811
    found = [Problem("compiled", "shop/__pycache__", "shop", 15, 0),
             Problem("lfs", "", "", 2, 0)]  # fmt: skip
    main = contents(modules=[module("shop")], problems=found)
    files = {one["file"] for one in page(read_with(world, holds, main))["problems"]}
    assert files == {"shop/__pycache__ (15 files)", "the repository (2 files)"}


def test_the_effect_comes_first_and_brings_its_badge(world: Any, holds: Any) -> None:  # noqa: F811
    line = Requirement("requirements.txt", 1, "xlrd", "", "", ["unpinned"])
    main = contents(
        modules=[module("shop")], requirements=[line], problems=[Problem("lfs", "x", "", 1, 0)]
    )
    commit = read_with(world, holds, main)
    stops, remark = page(commit)["problems"]
    assert stops["effect_look"]["tone"] == "danger" and remark["effect_look"]["tone"] == "warning"
    assert all(one["effect_look"]["icon"] for one in (stops, remark))
    meta = api_of("boss").get("/api/v1/views/source.commit").json()
    node = _find(meta, "problems")
    assert [column["name"] for column in node["columns"]][0] == "effect"
    weights = {column["name"]: column.get("weight") for column in node["columns"]}
    assert weights["text"] > weights["effect"]  # S11


def _find(tree: Any, field: str) -> Any:
    if isinstance(tree, dict):
        if tree.get("field") == field and "columns" in tree:
            return tree
        tree = list(tree.values())
    if isinstance(tree, list):
        return next((found for one in tree if (found := _find(one, field))), None)
    return None


# --- S10, C1, C2, C3 ---


def test_the_list_filters_and_explains_the_status() -> None:
    views = ElementTree.parse(SOURCE / "views/source_commit_views.xml")
    filters = {one.get("domain") for one in views.iter("filter")}
    assert "[('state', '=', 'waiting')]" in filters
    helps = [one.get("help") for one in views.iter("field") if one.get("name") == "state_label"]
    assert len(helps) == 2 and helps[0] and helps[0] == helps[1]


def test_a_missing_repository_is_a_click_away_for_who_may_add_one(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
) -> None:
    commit = read_with(world, holds, with_sub())
    (link,) = page(commit)["add_repository"]
    assert link["href"] == f"/repositories/new?project={world.a1.pk}&use=submodule"
    reader = api_of("consultant", "functional_consultant", project=world.a1)
    assert page(commit, reader)["add_repository"] is None


def test_a_limit_is_named_with_its_setting(world: Any, holds: Any) -> None:  # noqa: F811
    found = [Problem("manifest_large", "a/__manifest__.py", "a", 1, 0),
             Problem("requirements_large", "requirements.txt", "", 1, 0)]  # fmt: skip
    commit = read_with(world, holds, contents(modules=[module("a")], problems=found))
    for row in page(commit)["problems"]:
        assert "1 MB" in row["text"]
        assert "Maximum manifest size (MB)" in row["what_to_do"]
        assert "next commit" in row["what_to_do"]
