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
hold a worker thread until the task expires (about 10 minutes), starving every other operation.
The host's agent status already says it is stale; the next slot scans it again once it is back.
"""

from datetime import datetime

from django.core.exceptions import ValidationError
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit import services as audit
from base.audit.models import AuditEvent
from discovery.models import Resource
from discovery.observation import rescan_interval
from discovery.retention import PREFIX, rescans
from fleet.agents.models import Agent, Host
from fleet.agents.services import stale_after
from fleet.operations import services


def slot_seconds() -> int:
    return int(rescan_interval().total_seconds())


def offset(host_id: int) -> int:
    """Seconds into each slot at which this host becomes due: stable, and spread evenly even for
    consecutive ids (Knuth's multiplicative hash). The slot's last two minutes stay free (see
    above), so an interval of one or two minutes has no spreading."""
    return host_id * 2654435761 % 2**32 % max(1, slot_seconds() - 120)


def start_rescans(at: datetime | None = None) -> int:
    """Start a scan of each due host with an adopted resource and a live agent; returns how many
    were started. `at` places the call inside its slot (tests); liveness always uses the clock."""
    live = Agent.objects.filter(revoked_at=None, last_seen__gte=timezone.now() - stale_after())
    host_ids = (
        Resource.objects.filter(state=Resource.State.ADOPTED, host_id__in=live.values("host_id"))
        .exclude(host__state=Host.State.REVOKED)
        .values_list("host_id", flat=True)
        .distinct()
    )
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
                outcome=AuditEvent.Outcome.FAILED, detail={"reason": "; ".join(exc.messages)},
            )  # fmt: skip
            continue
        started += created
    return started
