# ruff: noqa: E501
"""M06-3 (9): the new tables in the lists of the locked `tests/test_tables_that_grow.py`.

That file is locked, so its lists (`GROWS`, `BOUNDED`, `SEEDERS`) are extended here, once, by
`tests/conftest.py` at the start of every run that reaches `platform/tests/`, whether the locked
file runs alone or with the rest. Incident history is kept 455 days (decision 0178) and pruned by
one job; a maintenance window, an alert rule and a mute are configuration and stay until someone
deletes them."""

import uuid
from datetime import timedelta
from typing import Any

from django.utils import timezone

from monitoring.tests.alerts_helpers import make_incident, model

PRUNE = "monitoring_prune_incidents"
RETENTION = "monitoring.incident_retention_days"
REASONS = {
    "monitoring_alertrule": "one row per event type the platform and its add-ons declare",
    "monitoring_maintenancewindow": "kept until an administrator deletes it; a few small rows",
    "monitoring_alertmute": "one row per person and muted environment or project; the person removes it",
}  # fmt: skip


def environment() -> Any:
    from base.tenancy.models import Client, Environment, Project

    suffix = uuid.uuid4().hex[:6]
    client = Client.objects.create(name=f"G{suffix}", slug=f"g{suffix}")
    project = Project.objects.create(client=client, name="P")
    return Environment.objects.create(project=project, client=client, name="E", kind="staging")


def seeder(age: timedelta, state: str = "recovered") -> Any:
    when = timezone.now() - age
    extra: dict[str, Any] = {"recovered_at": when} if state == "recovered" else {}
    found = make_incident(
        environment=environment(), state=state, opened_at=when, last_seen_at=when,
        **extra,
    )  # fmt: skip
    return model("Incident").objects.filter(pk=found.pk)


def outgoing_mail(age: timedelta) -> Any:
    """A queue row that stopped `age` ago."""
    from django.apps import apps

    rows = apps.get_model("mail_server", "OutgoingMail").objects
    row = rows.create(
        address="a@example.com",
        priority=1,
        state="sent",
        message_id="<x@x>",
        stopped_at=timezone.now() - age,
    )
    return rows.filter(pk=row.pk)


def register() -> None:
    from . import test_tables_that_grow as growth

    growth.GROWS["monitoring_incident"] = (PRUNE, RETENTION)
    growth.BOUNDED |= set(REASONS)
    growth.GROWS["mail_server_outgoingmail"] = (
        "prune_mail_queue",
        "base.mail_queue_retention_days",
    )
    growth.SEEDERS["mail_server_outgoingmail"] = outgoing_mail
    growth.SEEDERS["monitoring_incident"] = seeder
