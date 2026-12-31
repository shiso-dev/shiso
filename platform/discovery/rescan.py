"""Read-only monitoring (decision 0045): re-scan every host that has adopted resources.

Called by the `start_rescans` activity, once a minute. A re-scan is an
ordinary `host.discover` operation, so it takes the same path, audit and idempotency as a manual
one; its result updates `last_seen` and status and makes drift proposals (`ingest.py`), and never
changes what an operator adopted. The operation needs a principal: the system actor
(decisions 0058 and 0170). The idempotency key names the host and the slot (one re-scan
interval), so a repeated or concurrent call starts one scan per slot.

Hosts are spread over the slot so that a large fleet is not scanned in one burst: each host has a
stable offset inside the slot, the schedule runs every minute, and a host is started once its
offset has passed. The slot's last run comes a minute before its end, so no host is due later than
the run before that one: a run left out is caught up by the next, inside the same slot.

A host whose agent is not live is skipped: nobody would collect its tasks, and each step would
hold a thread of the background worker until the task expires (about 10 minutes), so the other
scans would wait. The host's agent status already says it is stale; the next slot scans it again
once it is back.

A scan that has not begun is `queued`: its first step (`scans.begin_scan`) makes it `running`. While
nothing serves the background queue its host gets no second one, or each slot would add one. After
a day it does, so a scan whose workflow was lost does not end the scans of its host.
"""

from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, QuerySet
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.audit.redaction import scrub_error_text
from discovery.models import Resource, Scan
from discovery.observation import rescan_interval, rescan_stale_after
from discovery.retention import PREFIX, rescans
from fleet.agents.models import Agent, Host
from fleet.agents.services import stale_after
from fleet.operations import services
from fleet.operations.models import Operation, OperationTarget

WAITS_AT_MOST = timedelta(days=1)  # then its host gets another scan


def slot_seconds() -> int:
    return int(rescan_interval().total_seconds())


def offset(host_id: int) -> int:
    """Seconds into each slot at which this host becomes due: stable, and spread evenly even for
    consecutive ids (Knuth's multiplicative hash). The slot's last two minutes stay free (see
    above), so an interval of one or two minutes has no spreading."""
    return host_id * 2654435761 % 2**32 % max(1, slot_seconds() - 120)


def _hosts() -> QuerySet[Resource, int]:
    """The ids of the hosts to scan: something adopted, and a live agent."""
    live = Agent.objects.filter(revoked_at=None, last_seen__gte=timezone.now() - stale_after())
    return (
        Resource.objects.filter(state=Resource.State.ADOPTED, host_id__in=live.values("host_id"))
        .exclude(host__state=Host.State.REVOKED)
        .values_list("host_id", flat=True)
        .distinct()
    )


def _waiting() -> QuerySet[OperationTarget]:
    """The re-scans that have not begun."""
    return OperationTarget.objects.filter(
        operation__in=rescans().filter(state=Operation.State.QUEUED)
    )


def held_up() -> bool:
    """Whether re-scans wait and none begins: nothing serves the background queue. Not when only the
    steps of a scan wait (its agent is silent), nor for one lost scan: of a host that is not scanned
    any more, or that a later scan has left behind."""
    since = timezone.now() - rescan_stale_after()
    begun = Scan.objects.filter(operation__in=rescans())
    later = begun.filter(
        host=OuterRef("target_host"), operation__created_at__gt=OuterRef("operation__created_at")
    )
    waited = _waiting().filter(operation__created_at__lt=since, target_host__in=_hosts())
    return (
        waited.exclude(Exists(later)).exists() and not begun.filter(started_at__gte=since).exists()
    )


def start_rescans(at: datetime | None = None) -> int:
    """Start a scan of each due host with an adopted resource and a live agent; returns how many
    were started. `at` places the call inside its slot (tests); liveness always uses the clock."""
    young = _waiting().filter(operation__created_at__gte=timezone.now() - WAITS_AT_MOST)
    host_ids = _hosts().exclude(host__in=young.values("target_host"))
    principal = system_actor()
    slot, into = divmod(int((at or timezone.now()).timestamp()), slot_seconds())
    started = 0
    done = set(  # one query instead of a no-op idempotent call per started host and minute
        rescans()
        .filter(idempotency_key__endswith=f":{slot}")
        .values_list("idempotency_key", flat=True)
    )
    due = (h for h in host_ids if offset(h) <= into and f"{PREFIX}{h}:{slot}" not in done)
    for host_id in sorted(due):
        try:
            _, created = services.create_operation(
                principal, action_type="host.discover", action_version=1, arguments={},
                targets=[{"type": "host", "id": host_id}],
                idempotency_key=f"{PREFIX}{host_id}:{slot}",
            )  # fmt: skip
        except ValidationError as exc:  # one host that cannot be scanned must not stop the rest
            audit.record(
                principal, "rescan.host_failed", ("host", str(host_id)),
                outcome=AuditEvent.Outcome.FAILED,
                detail={"reason": scrub_error_text("; ".join(exc.messages))},
            )  # fmt: skip
            continue
        started += created
    return started
