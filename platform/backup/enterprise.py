"""Until when the Odoo Enterprise of a database is valid, and databases with the same Odoo ID: what
the last backup of each database found in it. Odoo writes both itself; SHISO only reads them."""

import logging
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, NamedTuple

from django.db.models import Exists, F, OuterRef, QuerySet
from django.utils import timezone
from rest_framework.request import Request

from backup.api import BackupViewSet
from backup.models import Backup
from base.accounts.list_permissions import list_view
from base.configuration import declarations
from base.configuration.values import UnreadableValue, settings_value
from base.shell_parts import attention_item
from base.tenancy.models import Environment
from discovery.capabilities import effective_value
from discovery.models import Relation, Resource
from discovery.observation import rescan_stale_after
from discovery.workspace import environment_title

logger = logging.getLogger(__name__)
NOTICE = "backup.enterprise_notice_days"
NO_CHECK_FOR = timedelta(days=21)  # Odoo's own check runs once a week
ANOTHER = "another database"  # all that is said of one that this person may not see


class Known(NamedTuple):
    """The last finished backup of a database, and where both are."""

    backup: Backup
    database: Resource
    environment: Environment


def _last(rows: QuerySet[Backup]) -> QuerySet[Backup]:
    """The last finished backup of each database, of those made while it was where it is now: what
    an earlier client's backup says is not the business of the client it moved to."""
    newer = Backup.objects.filter(
        complete__isnull=False,
        environment=OuterRef("environment"),
        database=OuterRef("database"),
        started_at__gt=OuterRef("started_at"),
    )
    return rows.filter(
        ~Exists(newer),
        complete__isnull=False,
        environment=F("database__environment"),
        database__state=Resource.State.ADOPTED,
    )


def _known(rows: QuerySet[Backup]) -> list[Known]:
    return [
        Known(row, row.database, row.environment)
        for row in _last(rows).select_related("environment__project").prefetch_related(None)
        if row.database and row.environment
    ]


def _notice(environment: Environment) -> timedelta:
    try:
        days = settings_value(NOTICE, environment)
    except UnreadableValue as error:  # one client's bad value must not take Attention from all
        logger.warning("%s; its default applies", error)
        days = declarations.installed()[NOTICE].start()
    return timedelta(days=int(days))


def _state(until: date, environment: Environment) -> str:
    """The key of its look (`ResourceBackup.status_look`)."""
    left = until - datetime.now(UTC).date()
    if left < timedelta(0):
        return "ended"
    return "ends_soon" if left <= _notice(environment) else "valid"


def _day(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def _name(known: Known) -> str:
    return f"{known.database.name} ({environment_title(known.environment)})"


def _overdue(known: Known) -> datetime | None:
    """When Odoo last checked a production database, if that was too long ago when the database was
    read. In a copy for tests Odoo's scheduled actions are off, so there it is always too long."""
    read, checked = known.backup.data_as_of, known.backup.odoo_checked_at
    if known.environment.kind != "production" or not (read and checked):
        return None
    return checked if read - checked > NO_CHECK_FOR else None


# --- the page of a database ----------------------------------------------------------------------


def _community(databases: Iterable[int]) -> set[int]:
    """Those whose Odoo service the last scan found to be Odoo Community."""
    served = Relation.objects.filter(
        kind="serves",
        target__in=databases,
        source__state=Resource.State.ADOPTED,
        last_scan=F("source__last_scan"),
    ).select_related("source")
    return {r.target_id for r in served if effective_value(r.source, "edition") == "community"}


def _why_unknown(backup: Backup | None) -> str:
    if backup is None:
        return "No finished backup of this database"
    if backup.enterprise is None:
        return "The agent may be too old to read it"
    return "Odoo has not written a date"


def _databases(records: Sequence[Resource]) -> set[int]:
    return {
        r.pk
        for r in records
        if r.kind == Resource.Kind.DATABASE and r.state == Resource.State.ADOPTED
    }


def of_databases(records: Sequence[Resource], request: Request) -> dict[Any, Any]:
    """The value of the field `odoo_enterprise` of each record; None: it has no row."""
    values: dict[Any, Any] = dict.fromkeys(record.pk for record in records)
    databases = _databases(records)
    view = list_view(request, BackupViewSet) if databases else None
    if view is None:
        return values
    found = _known(view.get_queryset().filter(database__in=databases))
    known = {row.database.pk: row for row in found}
    unread = databases - {row.database.pk for row in found if row.backup.enterprise is not None}
    community = _community(unread) if unread else set()
    for pk in databases - community:
        backup = known[pk].backup if pk in known else None
        if backup and backup.enterprise is False:
            continue
        notes = []
        if backup is None or backup.enterprise_until is None:
            values[pk] = {"freshness": "unknown", "label": "Not known yet", "observed_at": None}
            notes.append(_why_unknown(backup))
        else:
            state = _state(backup.enterprise_until, known[pk].environment)
            said = "Ended on" if state == "ended" else "Valid until"
            values[pk] = {
                "freshness": state,
                "label": f"{said} {_day(backup.enterprise_until)}",
                "observed_at": backup.data_as_of,
            }
        if pk in known and (checked := _overdue(known[pk])):
            notes.append(f"Odoo last checked on {_day(checked)}")
        if notes:
            values[pk]["note"] = " · ".join(notes)
    return values


def with_the_same_id(records: Sequence[Resource], request: Request) -> dict[Any, Any]:
    """The value of the field `same_odoo_id` of each record; None: it has no row."""
    values: dict[Any, Any] = dict.fromkeys(record.pk for record in records)
    databases = _databases(records)
    view = list_view(request, BackupViewSet) if databases else None
    if view is None:
        return values
    ids = Backup.objects.filter(database__in=databases).exclude(odoo_id="").values("odoo_id")
    for found, unseen in _shared(_known(view.get_queryset().filter(odoo_id__in=ids))):
        for row in found:
            others = [
                {"name": _name(other), "href": f"/resources/{other.database.pk}"}
                for other in found
                if other is not row
            ]
            if row.database.pk in databases:
                values[row.database.pk] = others + ([{"name": ANOTHER}] if unseen else [])
    return values


# --- Attention -----------------------------------------------------------------------------------


class Finding(NamedTuple):
    kind: str
    label: str
    raised: datetime
    of: list[Known]  # the databases that this person may see; the first gives the address


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def _subscription(known: Known) -> Iterator[Finding]:
    """Of production only: what a copy for tests says stays as it was on the day of the copy."""
    backup, _, environment = known
    if environment.kind != "production":
        return
    name = _name(known)
    if until := backup.enterprise_until:
        state = _state(until, environment)
        if state == "ended":
            raised = _midnight(until + timedelta(days=1))
            yield Finding("enterprise_ended", f"{name}: ended on {_day(until)}", raised, [known])
        elif state == "ends_soon":
            raised, said = _midnight(until) - _notice(environment), f"valid until {_day(until)}"
            yield Finding("enterprise_ends_soon", f"{name}: {said}", raised, [known])
    if checked := _overdue(known):
        said = f"{name}: last ran on {_day(checked)}"
        yield Finding("enterprise_not_checked", said, checked + NO_CHECK_FOR, [known])


def _shared(rows: list[Known]) -> Iterator[tuple[list[Known], bool]]:
    """For each Odoo ID that a visible database shares: those that this person may see, and
    whether there is one that they may not; of that one they learn that it is there. A database that
    moved keeps its place in SHISO, or no scan finds it any more where it was.

    shortcut: one database that Odoo services reach at two addresses can count as two; tell them
    apart by the identity of the PostgreSQL server when a scan reads that."""
    seen = timezone.now() - rescan_stale_after()
    mine: dict[str, list[Known]] = {}
    for row in rows:
        if row.backup.odoo_id and row.database.last_seen > seen:
            mine.setdefault(row.backup.odoo_id, []).append(row)
    if not mine:
        return
    everywhere = _last(Backup.objects.filter(odoo_id__in=mine, database__last_seen__gt=seen))
    count = Counter(everywhere.values_list("odoo_id", flat=True))
    for odoo_id, found in mine.items():
        if count[odoo_id] < 2:
            continue
        yield sorted(found, key=lambda row: row.database.pk), count[odoo_id] > len(found)


def _same_id(rows: list[Known]) -> Iterator[Finding]:
    for found, unseen in _shared(rows):
        names = [_name(row) for row in found] + ([ANOTHER] if unseen else [])
        label = f"{', '.join(names[:-1])} and {names[-1]}"
        yield Finding("same_odoo_id", label, max(row.database.first_seen for row in found), found)


def _findings(view: Any) -> Iterator[Finding]:
    rows = _known(view.get_queryset())
    for row in rows:
        if row.backup.enterprise:
            yield from _subscription(row)
    yield from _same_id(rows)


def _clients_of(finding: Finding) -> set[int]:
    return {row.environment.client_id for row in finding.of}


def clients(request: Request, view: Any) -> Iterable[int | None]:
    return [client for finding in _findings(view) for client in _clients_of(finding)]


def items(request: Request, view: Any) -> list[dict[str, Any]]:
    return [
        attention_item(
            finding.kind,
            finding.of[0].database,
            finding.label,
            finding.raised,
            f"/resources/{finding.of[0].database.pk}",
            _clients_of(finding),
            any(row.environment.kind == "production" for row in finding.of),
        )
        for finding in _findings(view)
    ]
