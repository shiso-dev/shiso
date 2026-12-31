"""Backups as a part that a server can be set up for (`server_config.setup`)."""

from typing import Any

from django.core.exceptions import ValidationError

from backup import actions
from base.tenancy.models import Environment
from discovery.models import Resource
from server_config.setup import Part, services_of

NO_DATABASE = "Choose a database of this environment on this server."
NOT_SERVED = "Choose a database that this Odoo service serves."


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
    # what nobody adopted can be taken away, and never set up
    if database is None or (
        arguments["action"] == "allow" and database.state != Resource.State.ADOPTED
    ):
        raise ValidationError(NO_DATABASE)
    if arguments["action"] == "allow" and not _backed_up_by(environment, runtime, database):
        raise ValidationError(NOT_SERVED)
    return {"database": database.name, "database_number": database.pk}, [database.name]


def _backed_up_by(environment: Environment, runtime: Resource, database: Resource) -> bool:
    """With several services, a database's backup is the job of the one that `service_of` says."""
    if len(services_of(environment.pk)) < 2:
        return True
    service = actions.service_of(database)
    return service is not None and service.pk == runtime.pk


def databases(environment: Environment, runtime: Resource) -> list[dict[str, Any]]:
    found = Resource.objects.filter(
        kind="database",
        state=Resource.State.ADOPTED,
        environment=environment,
        host_id=runtime.host_id,
    )
    return [
        {"id": database.pk, "name": database.name}
        for database in found.order_by("name")
        if _backed_up_by(environment, runtime, database)
    ]


PART = Part(
    frozenset({"database"}),
    build,
    label="Backups of a database",
    word="backups",
    ready_label="Backups of",
    typed_removal="sudo shiso-agent job remove backup --name e{environment}-d{database}",
    databases=databases,
)
