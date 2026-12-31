"""The check of a deploy against a server that lies, repeats itself or does not answer, and people
who ask too often or may not ask at all."""

from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as
from discovery.models import Resource

from .test_deploy_check_run import URL, Deploys, rows, world

__all__ = ["world"]
pytestmark = pytest.mark.django_db
SENTENCE = "18.0 checked by SHISO, nothing stands in the way"
ONE = ["acme_prod/base,installed,18.0.1.3,0"]


def test_a_second_check_asks_for_odoos_own_modules_again(world: Deploys) -> None:
    deployment = world.checked()["id"]
    world.act(deployment, "check")
    asked = world.run(world.operation(deployment))
    assert [s["args"].get("question") for s in asked[1:]] == ["modules", "own_modules"]


@pytest.mark.parametrize(
    "changes",
    [
        {"version": SENTENCE},
        {"version": ""},
        {"next": SENTENCE},
        {"next": 7},
        {"folders": ["odoo", SENTENCE]},
    ],
)
def test_a_text_without_its_form_ends_the_check(world: Deploys, changes: dict[str, Any]) -> None:
    found = world.checked(answers=[world.facts(ONE, **changes)])
    assert found["state"] == "failed" and SENTENCE not in found["failure"]


@pytest.mark.parametrize("second", ["acme_prod/base", "a"])
def test_a_next_page_that_is_not_further_on_ends_the_check(world: Deploys, second: str) -> None:
    pages = [world.facts(ONE, next="acme_prod/base"), world.facts(ONE, next=second)]
    found = world.checked(answers=pages)
    assert found["state"] == "failed"


def test_more_than_an_honest_server_can_send_ends_the_check(
    world: Deploys, monkeypatch: Any
) -> None:
    monkeypatch.setattr("deploy.checking.MOST_READ", 10)
    found = world.checked(answers=[world.facts()])
    assert found["state"] == "failed" and "longer" in found["failure"]


def test_a_refusal_of_the_server_is_said_in_shisos_words(world: Deploys) -> None:
    refused = {"result": "refused", "environment": str(world.env.pk), "reason": SENTENCE}
    found = world.checked(answers=[refused])
    assert found["state"] == "failed" and SENTENCE not in found["failure"]
    assert "shiso-agent job allow databases" in found["failure"]


def test_a_release_that_is_a_sentence_is_no_answer(world: Deploys) -> None:
    found = world.checked(check=world.answer(release=SENTENCE), answers=[])
    assert found["state"] == "failed" and SENTENCE not in found["failure"]


def test_after_a_failed_check_the_old_plan_keeps_its_time_and_takes_no_ticks(
    world: Deploys,
) -> None:
    before = world.checked()
    world.act(before["id"], "check")
    world.run(world.operation(before["id"]), [{"result": "busy"}])
    after = world.read(before["id"])
    assert after["state"] == "failed" and after["checked_at"] == before["checked_at"]
    assert world.act(before["id"], "tick", modules={"shop": False}).status_code == 409


@pytest.mark.parametrize("action", ["check", "tick"])
def test_who_sees_but_may_not_deploy_is_forbidden_and_it_is_kept(
    world: Deploys, action: str
) -> None:
    deployment = world.checked()["id"]
    consultant = world.person("functional_consultant")
    before = AuditEvent.objects.filter(outcome="denied").count()
    assert world.act(deployment, action, consultant).status_code == 403
    assert AuditEvent.objects.filter(outcome="denied").count() == before + 1


def test_the_same_request_twice_makes_one_deployment(world: Deploys) -> None:
    body = {"environment": world.env.pk, "commit": world.commit.pk}
    before = rows()
    said = [
        api_as(world.admin).post(URL, body, format="json", HTTP_IDEMPOTENCY_KEY="k" * 32)
        for _ in range(2)
    ]
    assert [r.status_code for r in said] == [201, 201]
    assert said[0].json()["id"] == said[1].json()["id"]
    assert rows() == (before[0] + 1, before[1] + 1)


def test_the_list_reads_no_plan_and_no_more_for_more_rows(world: Deploys) -> None:
    def listed() -> list[str]:
        with CaptureQueriesContext(connection) as queries:
            assert api_as(world.admin).get(URL).status_code == 200
        return [q["sql"] for q in queries.captured_queries]

    world.checked()
    listed()  # what a process loads once
    one = listed()
    world.checked()
    world.checked()
    three = listed()
    assert len(three) == len(one)
    assert not any('"deploy_deployment"."plan",' in sql for sql in three)
    assert not any('"deploy_deployment"."ticks"' in sql for sql in three)


def test_one_environment_has_three_open_checks_at_most(world: Deploys) -> None:
    for _ in range(3):
        assert world.ask(world.admin).status_code == 201
    before = rows()
    response = world.ask(world.admin)
    assert response.status_code == 409 and "environment" in response.json()["detail"]
    assert rows() == before


@pytest.mark.parametrize("slots,per_client,word", [(2, 6, "all projects"), (32, 1, "client")])
def test_checks_leave_places_for_others(
    world: Deploys, settings: Any, slots: int, per_client: int, word: str
) -> None:
    from base.configuration.models import Setting
    from base.configuration.values import forget

    settings.SHISO_WORKER_ACTIVITY_SLOTS = slots
    Setting.objects.filter(key="source.fetches_per_client").update(value=str(per_client))
    forget()
    assert world.ask(world.admin).status_code == 201
    response = world.ask(world.admin)
    assert response.status_code == 409 and word in response.json()["detail"]


def test_a_scan_that_says_a_sentence_for_a_version_is_not_repeated(world: Deploys) -> None:
    runtime = Resource.objects.get(kind="runtime", name="odoo18.service")
    world.change(attributes={**runtime.attributes, "version": {"value": SENTENCE + " 19"}})
    found = world.checked()
    assert found["state"] == "ready" and SENTENCE not in found["failure"]
