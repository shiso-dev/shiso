"""What the user look found: the window Approve and the tab Plan say the same about whom a change
reaches, in words a person understands, and a waiting operation says who can approve."""

import json
from typing import Any

import pytest

from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import api_as

from .shared_plan_helpers import Shared, change, read

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(monkeypatch) -> Shared:
    world = Shared(monkeypatch)
    world.action()
    world.box = [change(world.stg, world.other)]
    return world


def reach_rows(data: dict[str, Any]) -> list[str]:
    return [r["what"] for r in data["plan_rows"] if r["what"].startswith("Also affects ")]


def test_the_window_gets_the_words_of_the_tab_plan(world):
    rita = world.person("rita", "developer", world.a)
    operation = world.create(world.stg, rita)
    for user, words in (
        (rita, "1 other environment that you cannot see"),
        (world.boss, "zulu-project / zulu-box (Zulu Holding)"),
    ):
        data = read(user, operation)
        assert data["also_affects"] == [words]
        assert reach_rows(data) == [f"Also affects {words}"]


def test_several_others_are_counted_with_their_noun(world):
    world.box = [change(world.stg, world.other, world.third)]
    rita = world.person("rita", "developer", world.a)
    data = read(rita, world.create(world.stg, rita))
    assert data["also_affects"] == ["2 other environments that you cannot see"]


def test_the_project_stands_once(world):
    named = Environment.objects.filter(pk=world.other.pk)
    named.update(name="zulu-project / Staging")
    data = read(world.boss, world.create(world.stg))
    assert data["also_affects"] == ["zulu-project / Staging (Zulu Holding)"]


def test_each_environment_has_a_line_of_its_own(world):
    """A client's name may hold a comma, so names in one line cannot be counted."""
    world.box = [change(world.stg, world.other, world.third)]
    data = read(world.boss, world.create(world.stg))
    assert len(data["also_affects"]) == 2
    assert reach_rows(data) == [f"Also affects {said}" for said in data["also_affects"]]


def test_what_nobody_can_place_says_what_it_is_and_who_can_approve(world):
    world.box = [change(world.stg, unassigned=True)]
    [said] = read(world.boss, world.create(world.stg))["also_affects"]
    assert "not linked to an environment" in said and "administrator" in said
    # the plan is made from the stored check: linking and revising would change nothing
    assert "Discovery" not in said


def test_who_does_not_read_the_plan_gets_no_words_about_it(world):
    operation = world.create(world.stg)
    carl = world.person("carl", "functional_consultant", world.a)
    assert "also_affects" not in read(carl, operation)


def test_a_waiting_operation_has_no_steps_and_says_who_can_approve(world):
    operation = world.create(world.stg)
    data = read(world.boss, operation)
    assert data["has_steps"] is False
    assert data["approval_note"] == (
        "Waits for somebody who may approve for all environments it affects."
    )
    assert world.approve(world.boss, operation).status_code == 200
    assert read(world.boss, operation)["approval_note"] == ""


def test_the_unassigned_waits_for_an_administrator(world):
    world.box = [change(world.stg, unassigned=True)]
    data = read(world.boss, world.create(world.stg))
    assert data["approval_note"] == "Waits for an administrator."


def test_steps_is_a_page_only_when_there_are_steps(world):
    form = api_as(world.boss).get("/api/v1/views/operations.Operation").json()["form"]
    assert '["has_steps", "=", false]' in json.dumps(form)
