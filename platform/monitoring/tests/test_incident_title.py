"""An incident's title is the name alone, and its kind stands apart from it, everywhere."""

from importlib import import_module
from typing import Any

import pytest
from django.apps import apps

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from monitoring.incidents import subject_text
from monitoring.models import Delivery, Incident
from monitoring.readings import Subject

from .alerts_helpers import make_incident
from .channel_helpers import make_channel

pytestmark = pytest.mark.django_db
VIEWS = "/api/v1/views/{}"


def views(model: str) -> Any:
    response = api_as(make_admin(f"boss-{model}")).get(VIEWS.format(model))
    assert response.status_code == 200, response.content
    return response.json()


def test_the_title_is_the_name_and_what_the_measurement_adds():
    assert subject_text(Subject("Acme ERP / Production")) == "Acme ERP / Production"
    assert subject_text(Subject("Scheduled jobs", detail="a, b")) == "Scheduled jobs (a, b)"


def test_list_card_and_form_show_the_kind_as_a_field_of_its_own():
    shown = views("incidents")
    columns = [node["field"] for node in shown["list"]["children"]]
    assert columns[:2] == ["subject", "event_label"]
    assert (shown["card"]["title"], shown["card"]["secondary"]) == ("subject", "event_label")
    assert shown["form"]["title"] == "title"  # "Service stopped on Production"
    assert '"event_label"' in str(shown["form"]).replace("'", '"')


def test_the_delivery_log_names_the_kind_too(world):
    found = make_incident(environment=world.envs["A1-stg"], subject="A1-stg")
    row = Delivery.objects.create(
        incident=found, channel=make_channel("email"), message_kind="opened"
    )
    answer = api_as(make_admin("boss")).get(f"/api/v1/models/monitoring.delivery/{row.pk}")
    assert answer.status_code == 200, answer.content
    assert (answer.json()["subject"], answer.json()["event_label"]) == ("A1-stg", found.rule.label)
    assert "event_label" in [node["field"] for node in views("delivery-log")["list"]["children"]]


def test_attention_gives_the_kind_beside_the_name_and_finds_it(world):
    found = make_incident(environment=world.envs["A1-stg"], subject="A1-stg")
    api = api_as(make_admin("boss"))
    rows = api.get("/api/v1/attention", {"search": found.rule.label}).json()["results"]
    assert [(r["label"], r["detail"]) for r in rows] == [
        ("A1-stg", f"Critical \u00b7 {found.rule.label}")
    ]
    others = api.get("/api/v1/attention").json()["results"]
    own = ("open_incident", "unknown_environment")  # each says something of its own
    assert {r["detail"] for r in others if r["kind"] not in own} <= {""}


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Acme ERP / Production: Service stopped", "Acme ERP / Production"),
        ("web: 1: Service stopped", "web: 1"),
        ("Scheduled jobs: Job not run in time (a, b)", "Scheduled jobs (a, b)"),
        ("Platform: Database large", "Platform"),
        ("Production", "Production"),
    ],
)
def test_titles_stored_before_lose_the_kind(before, after):
    found = make_incident(event_type="database_size_high", subject=before)
    import_module("monitoring.migrations.0010_incident_titles").take_the_kind_out(apps, None)
    assert Incident.objects.get(pk=found.pk).subject == after


def test_the_list_is_still_searched_by_the_kinds_words(world):
    found = make_incident(environment=world.envs["A1-stg"], subject="A1-stg")
    api = api_as(make_admin("boss"))
    answer = api.get("/api/v1/models/monitoring.incident/", {"search": found.rule.label})
    assert answer.json()["count"] == 1, answer.content
    options = views("incidents")["list"]["search_options"]
    labels = [option["label"] for option in options]
    assert labels == ["Incident", "Kind", "Client", "Acknowledged by"]
