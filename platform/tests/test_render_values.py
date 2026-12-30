"""The shared renderer gets labels, looks and widgets from the model, not from each screen."""

import json
import re
from datetime import timedelta
from typing import Any

import pytest
from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.utils import timezone

from base import shell_parts
from base.audit import services as audit
from base.modules.api import NOT_FOUND
from base.modules.models import Module
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401
from base.view_engine.declarations import Field, walk
from base.view_engine.registry import declarations
from discovery import workspace
from discovery.extensions import HostDiscovery
from fleet.agents.models import Agent, Host
from fleet.operations.read_api import STATUS_WORDS
from monitoring import health
from shiso import attention

pytestmark = pytest.mark.django_db


def view_fields() -> list[tuple[str, str, Field]]:
    """(model, view, node) for every field of every loaded list and form."""
    return [
        (label, kind, node)
        for label, views in declarations().items()
        for kind, root in (("list", views.list), ("form", views.form))
        for node in walk(root)
        if isinstance(node, Field)
    ]


def model_field(label: str, name: str) -> Any:
    try:
        return apps.get_model(label)._meta.get_field(name)
    except FieldDoesNotExist:
        return None


def test_a_date_time_is_never_drawn_as_text_and_every_choice_has_its_label():
    wrong = []
    for label, kind, node in view_fields():
        column = model_field(label, node.field)
        if isinstance(column, models.DateTimeField) and node.widget == "text":
            wrong.append(f"{label} {kind} {node.field}: date-time as text")
        choices = getattr(column, "flatchoices", None)
        if choices and {str(v) for v, _ in choices} - set(node.labels):
            wrong.append(f"{label} {kind} {node.field}: labels missing")
    assert wrong == []


def test_a_choice_the_model_gives_a_look_is_drawn_as_a_status():
    plain = [
        f"{label} {kind} {node.field}: {node.widget}"
        for label, kind, node in view_fields()
        if getattr(model_field(label, node.field), "flatchoices", None)
        and looks_of(label, node.field)
        and node.widget != "status"
    ]
    assert plain == []


def test_a_choice_is_named_in_sentence_case():
    """Django's own label for `gave_up` is "Gave Up"."""
    titled = {
        f"{label} {node.field}: {words}"
        for label, _, node in view_fields()
        for words in node.labels.values()
        if re.search(r"[a-z] [A-Z][a-z]", words)
    }
    assert titled == set()


def test_a_message_kind_has_a_label():
    labels = {n.field: n.labels for m, _, n in view_fields() if m == "monitoring.Delivery"}
    assert labels["message_kind"] == {
        "opened": "Opened", "reminder": "Reminder", "recovered": "Recovered",
    }  # fmt: skip


def test_a_widget_named_in_the_xml_wins_over_the_type():
    widgets = {(label, kind, node.field): node.widget for label, kind, node in view_fields()}
    assert widgets["tenancy.Environment", "list", "kind"] == "environment_type"
    assert widgets["monitoring.MaintenanceWindow", "form", "starts_at"] == "time"


def test_every_field_shown_as_a_status_has_a_look_for_each_choice():
    wrong = []
    for label, kind, node in view_fields():
        if node.widget not in ("status", "observed", "capabilities"):
            continue
        column = model_field(label, node.field)
        missing = {str(v) for v, _ in getattr(column, "flatchoices", None) or ()} - set(node.looks)
        if not node.looks or missing:
            wrong.append(f"{label} {kind} {node.field}: {sorted(missing) or 'no look'}")
    for label, views in declarations().items():
        if views.card and views.card.statuses and not views.card.looks:
            wrong.append(f"{label} card: no look")
    assert wrong == []


def looks_of(label: str, name: str) -> dict[str, Any]:
    from base.view_engine.looks import looks_of

    return looks_of(label, name)


@pytest.mark.parametrize(
    ("label", "name", "words"),
    [
        ("operations.Operation", "status", set(STATUS_WORDS.values())),
        (
            "discovery.Resource",
            "isolation_label",
            {*workspace.ISOLATION_LABELS.values(), workspace.NOT_KNOWN},
        ),
        (
            "tenancy.Environment",
            "runtime_sharing",
            {*workspace.ISOLATION_LABELS.values(), workspace.NOT_KNOWN},
        ),
        ("accounts.User", "status", {"Active", "Inactive", "Invited", "Not invited"}),
        ("modules.Module", "state_label", {"Installed", "To install", NOT_FOUND}),
        ("tenancy.Environment", "observation", {"fresh", "stale", "offline", "unknown"}),
        ("tenancy.Project", "environment_statuses", {"fresh", "stale", "offline", "unknown"}),
        ("agents.Host", "card_status", {"pending", "enrolled", "offline", "revoked"}),
        ("monitoring.Incident", "severity", {"critical", "warning", "info"}),
        ("monitoring.Incident", "state", {"open", "acknowledged", "recovered"}),
    ],
)
def test_every_computed_word_has_a_look(label, name, words):
    assert words - set(looks_of(label, name)) == set()


def test_an_extension_changes_a_look_the_model_has(monkeypatch):
    changed = {"state": {"pending": ("info", "clock", "Waiting to enrol")}}
    monkeypatch.setattr(HostDiscovery, "status_look", changed, raising=False)
    assert looks_of("agents.Host", "state")["pending"]["tone"] == "info"


def test_every_module_state_reads_as_a_word_that_has_a_look():
    words = {Module(state=state).get_state_display() for state in Module.State.values}
    assert set(looks_of("modules.Module", "state_label")) == {*words, NOT_FOUND}


def test_a_look_a_module_changes_shows_in_attention_and_health_too(users, monkeypatch):  # noqa: F811
    silent = a_server(users["admin"], "silent", "enrolled", 600)
    changed = {"card_status": {"offline": ("warning", "warning", "Silent")}}
    monkeypatch.setattr(HostDiscovery, "status_look", changed, raising=False)
    queue = api_as(users["admin"]).get("/api/v1/attention").json()["results"]
    (row,) = [row for row in queue if row["kind"] == "offline_host"]
    assert (row["status"], row["tone"], row["icon"]) == ("Silent", "warning", "warning")
    assert health.for_hosts([silent])[silent.pk]["status_label"] == "Silent"


def test_an_attention_kind_with_a_word_of_its_model_has_the_look_of_it():
    compared, wrong = set(), []
    for source in shell_parts.load().attention:
        if source.viewset is None:  # scheduled work: a line about no record
            continue
        label = source.viewset.api.model
        classes = apps.get_model(label).__mro__  # an extension may bring a field of its own
        names = {name for cls in classes for name in cls.__dict__.get("status_look", {})}
        looks = [look for name in names for look in looks_of(label, name).values()]
        for kind in source.kinds:
            same = {(look["tone"], look["icon"]) for look in looks if look["label"] == kind.status}
            compared |= {kind.key} if same else set()
            if same - {(kind.tone, kind.icon)}:
                wrong.append(f"{kind.key} ({label}): {kind.tone} {kind.icon}, the model {same}")
    assert wrong == []
    assert {"failed_operation", "waiting_for_approval", "offline_host"} <= compared


def test_every_attention_kind_and_health_word_has_a_look():
    assert [k.key for k in attention.KIND.values() if not (k.status and k.tone and k.icon)] == []
    schema: Any = health.SCHEMA["properties"]
    statuses = set(schema["status"]["enum"])
    assert statuses - set(health.STATUS_WORDS) == set()
    states = set(schema["layers"]["items"]["properties"]["state"]["enum"])
    assert states - set(health.LAYER_LOOKS) == set()


def a_server(admin: Any, name: str, state: str, seen_minutes_ago: int | None) -> Host:
    revoked = timezone.now() if state == "revoked" else None
    host = Host.objects.create(name=name, state=state, revoked_at=revoked, created_by=admin)
    if state != "pending":
        seen = None
        if seen_minutes_ago is not None:
            seen = timezone.now() - timedelta(minutes=seen_minutes_ago)
        Agent.objects.create(
            host=host, public_key=name.ljust(44, "="), agent_version="1", protocol_min=1,
            protocol_max=1, last_seen=seen, revoked_at=revoked,
        )  # fmt: skip
    return host


def test_one_server_state_reads_one_word_everywhere(users):  # noqa: F811
    admin = users["admin"]
    wanted = {
        "Waiting to enrol": a_server(admin, "waiting", "pending", None),
        "Online": a_server(admin, "live", "enrolled", 0),
        "Offline": a_server(admin, "silent", "enrolled", 600),
        "Revoked": a_server(admin, "gone", "revoked", 600),
    }
    client = api_as(admin)
    listed = client.get("/api/v1/models/agents.host/").json()["results"]
    rows = {row["id"]: row for row in listed}
    queue = client.get("/api/v1/attention", {"page_size": 100}).json()["results"]
    servers = ("offline_host", "pending_host")
    said = {row["label"]: row["status"] for row in queue if row["kind"] in servers}
    looks = looks_of("agents.Host", "card_status")
    measured = health.for_hosts(list(wanted.values()))
    for word, host in wanted.items():
        row = rows[host.pk]
        assert row["state_label"] == word  # list and form
        assert looks[row["card_status"][0]]["label"] == word  # card
        assert measured[host.pk]["status_label"] == word  # health
        assert said.get(host.name) == (None if word == "Online" else word)  # attention
    found = client.get("/api/v1/attention", {"search": "waiting to enrol"}).json()["results"]
    assert [row["label"] for row in found] == ["waiting"]


def test_the_audit_api_gives_the_detail_as_a_scrubbed_object(users):  # noqa: F811
    event = audit.record(
        users["admin"], "grant.created", ("accounts.grant", "7"),
        detail={"role": "developer", "password": "hunter2"},
    )  # fmt: skip
    body = api_as(users["admin"]).get(f"/api/v1/models/audit.auditevent/{event.pk}").json()
    assert body["detail"]["role"] == "developer"
    assert "hunter2" not in json.dumps(body["detail"])
