"""agents_helpers: the part that needs fleet (MOD1 part 4b)."""

import uuid
from datetime import timedelta
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.utils import timezone

from base.tests.agents_helpers import MACHINE_ID, AgentClient, public_b64
from base.tests.invitations_grants_helpers import make_user
from base.tracking import track
from fleet.agents.models import Agent, AgentTask, Host
from fleet.agents.tasks import issue_task
from fleet.operations.models import Operation


def make_host(name: str | None = None, *, enrolled: bool = False, pk: int | None = None) -> Host:
    host = Host.objects.create(
        pk=pk,
        name=name or f"host-{uuid.uuid4().hex[:6]}",
        created_by=make_user(f"h{uuid.uuid4().hex[:8]}"),
    )
    if enrolled:
        host.machine_id, host.state, host.enrolled_at = MACHINE_ID, "enrolled", timezone.now()
        host.save()
        track(host, None)
    return host


def make_agent(
    key: Ed25519PrivateKey | None = None, *, host: Host | None = None, **fields: Any
) -> tuple[Agent, AgentClient]:
    """An enrolled, live agent and a client that signs as it."""
    key = key or Ed25519PrivateKey.generate()
    agent = Agent.objects.create(
        host=host or make_host(enrolled=True),
        public_key=public_b64(key),
        agent_version="0.1.0",
        protocol_min=1,
        protocol_max=1,
        **{"last_seen": timezone.now(), **fields},
    )
    return agent, AgentClient(str(agent.pk), key)


def make_operation() -> Operation:
    return Operation.objects.create(
        principal=make_user(f"o{uuid.uuid4().hex[:8]}"),
        action_type="noop.echo",
        action_version=1,
        idempotency_key=uuid.uuid4().hex,
        request_hash="x",
        targets=[],
    )


def make_task(
    agent: Agent, *, type: str = "host.facts", generation: int = 0, **kw: Any
) -> AgentTask:
    return issue_task(
        agent=agent,
        operation=kw.pop("operation", None) or make_operation(),
        step_id=kw.pop("step_id", "step-1"),
        type=type,
        type_version=1,
        args=kw.pop("args", {"limit": 10}),
        resource=kw.pop("resource", "environment:5"),
        fencing_generation=generation,
        authority_ref="approval:42",
        ttl=kw.pop("ttl", timedelta(minutes=15)),
    )
