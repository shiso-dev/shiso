"""Backups as a part that a server can be set up for (`server_config.setup`)."""

from typing import Any

from django.core.exceptions import ValidationError

from base.tenancy.models import Environment
from discovery.models import Resource
from server_config.setup import Part

NO_DATABASE = "Choose a database of this environment on this server."


def build(
    environment: Environment, runtime: Resource, arguments: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    number = arguments.get("database")
    database = (
        Resource.objects.filter(
            pk=number, kind="database", environment=environment, host_id=runtime.host_id
        ).first()
        if type(number) is int
        else None
    )
    if database is None:
        raise ValidationError(NO_DATABASE)
    return {"database": database.name, "database_number": database.pk}, [database.name]


def databases(environment: Environment, runtime: Resource) -> list[dict[str, Any]]:
    found = Resource.objects.filter(
        kind="database", environment=environment, host_id=runtime.host_id
    )
    return [dict(row) for row in found.order_by("name").values("id", "name")]


PART = Part(
    frozenset({"database"}),
    build,
    label="Backups of a database",
    word="backups",
    ready_label="Backups of",
    databases=databases,
)
