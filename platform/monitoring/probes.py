"""The probes the heartbeat reply asks an agent to run, and how often (decision 0170, point 1).

The platform names probes by id only; what a probe does lives in the server's own file. An
environment on the server gets the id `e<environment key>`; the id's slot on the environment is
stored the first time it is named and never reused (`ProbeSlot`)."""

import logging

from django.db import IntegrityError, transaction
from django.db.models import QuerySet

from discovery.models import Resource
from fleet.agents.models import Agent
from monitoring.models import ProbeSlot
from monitoring.models.probe_slot import SLOTS

MAX_PROBES = 200  # the reply's `maxItems`
log = logging.getLogger(__name__)


class SlotsFull(Exception):
    """The environment already has its probes; the message says why a probe was refused."""


def probe_id(environment_id: int) -> str:
    return f"e{environment_id}"


def slot_for(environment_id: int, probe: str) -> int:
    """The probe's slot on its environment, given on first sight. A fourth probe is refused."""
    existing = ProbeSlot.objects.filter(environment_id=environment_id, probe_id=probe)
    if (found := existing.values_list("slot", flat=True).first()) is not None:
        return found
    taken = set(
        ProbeSlot.objects.filter(environment_id=environment_id).values_list("slot", flat=True)
    )
    free = next((slot for slot in range(SLOTS) if slot not in taken), None)
    if free is None:
        raise SlotsFull(
            f"Environment {environment_id} already has {SLOTS} probes; {probe!r} is not sampled."
        )
    try:
        with transaction.atomic():
            ProbeSlot.objects.create(environment_id=environment_id, probe_id=probe, slot=free)
    except IntegrityError:  # another heartbeat took the slot first
        return slot_for(environment_id, probe)
    return free


def held_environments(agent: Agent) -> QuerySet[Resource, int]:
    """The environments that have an adopted resource on the agent's server: the only ones it
    gets a probe for and the only ones it may write samples for."""
    return (
        Resource.objects.filter(
            host_id=agent.host_id,
            state=Resource.State.ADOPTED,
            environment__isnull=False,
        )
        .order_by("environment_id")
        .values_list("environment_id", flat=True)
        .distinct()
    )


def probe_list(agent: Agent) -> list[dict[str, str]]:
    """One probe per environment the agent's server holds."""
    environments = held_environments(agent)
    probes: list[dict[str, str]] = []
    for environment_id in environments[:MAX_PROBES]:
        try:
            slot_for(environment_id, probe_id(environment_id))
        except SlotsFull as refused:
            log.warning("%s", refused)
            continue
        probes.append({"id": probe_id(environment_id)})
    return probes
