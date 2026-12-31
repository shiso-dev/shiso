"""SEC: the agent nonce store is a table with a unique key (agent-v1.md section 4.4, step 9).

(a) a repeat is refused, (b) a live nonce survives any number of later ones, (c) the prune command
deletes only expired rows, (d) `last_seen` is written at most every 30 s, (e) an unauthenticated
caller adds no rows. The concurrent case of (a) lives in test_nonce_atomicity.py.
"""

from datetime import datetime, timedelta
from io import StringIO

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.core.management import call_command
from django.utils import timezone

from base.tests.agents_helpers import AgentClient, error_of
from fleet.agents import protocol
from fleet.agents.models import Agent, AgentNonce
from fleet.agents.nonces import record_nonce

from .agents_helpers import make_agent

pytestmark = pytest.mark.django_db


def test_a_nonce_used_twice_is_refused():
    _, client = make_agent()
    assert client.get("/agent/v1/tasks/next", nonce="a" * 22).status_code == 204
    error_of(client.get("/agent/v1/tasks/next", nonce="a" * 22), 401, "replayed_nonce")
    assert record_nonce("k") and not record_nonce("k")


def test_a_live_nonce_survives_more_than_100000_later_ones():
    _, client = make_agent()
    assert client.get("/agent/v1/tasks/next", nonce="b" * 22).status_code == 204
    now = timezone.now()
    AgentNonce.objects.bulk_create(
        [AgentNonce(key=f"zz-{i:07}", created_at=now) for i in range(100_500)], batch_size=10_000
    )
    error_of(client.get("/agent/v1/tasks/next", nonce="b" * 22), 401, "replayed_nonce")


def test_prune_deletes_only_rows_older_than_the_retention_time():
    now = timezone.now()
    keep = timedelta(seconds=protocol.NONCE_RETENTION_SECONDS)
    AgentNonce.objects.bulk_create(
        [
            AgentNonce(key="old", created_at=now - keep - timedelta(seconds=5)),
            AgentNonce(key="edge", created_at=now - keep + timedelta(seconds=5)),
            AgentNonce(key="new", created_at=now),
        ]
    )
    call_command("prune", "prune_agent_nonces", "--dry-run", stdout=StringIO())
    assert AgentNonce.objects.count() == 3
    call_command("prune", "prune_agent_nonces", stdout=StringIO())
    assert sorted(AgentNonce.objects.values_list("key", flat=True)) == ["edge", "new"]


def _last_seen(agent: Agent) -> datetime | None:
    return Agent.objects.get(pk=agent.pk).last_seen


def test_last_seen_is_written_at_most_every_30_seconds():
    agent, client = make_agent()
    old = timezone.now() - timedelta(seconds=40)
    Agent.objects.filter(pk=agent.pk).update(last_seen=old)
    assert client.get("/agent/v1/tasks/next", nonce="c" * 22).status_code == 204
    first = _last_seen(agent)
    assert first is not None and first > old  # older than 30 s: rewritten
    assert client.get("/agent/v1/tasks/next", nonce="d" * 22).status_code == 204
    assert _last_seen(agent) == first  # within 30 s: not rewritten
    Agent.objects.filter(pk=agent.pk).update(last_seen=timezone.now() - timedelta(seconds=31))
    assert client.get("/agent/v1/tasks/next", nonce="e" * 22).status_code == 204
    seen = _last_seen(agent)
    assert seen is not None and (timezone.now() - seen).total_seconds() < 5  # rewritten


def test_a_never_seen_agent_gets_its_first_last_seen():
    agent, client = make_agent(last_seen=None)
    client.get("/agent/v1/tasks/next", nonce="f" * 22)
    assert _last_seen(agent) is not None


def test_an_unauthenticated_caller_adds_no_rows():
    agent, client = make_agent()
    impostor = AgentClient(str(agent.pk), Ed25519PrivateKey.generate())
    error_of(impostor.get("/agent/v1/tasks/next", nonce="g" * 22), 401, "invalid_signature")
    error_of(impostor.get("/agent/v1/tasks/next"), 401, "invalid_signature")  # no nonce chosen
    assert AgentNonce.objects.count() == 0
    assert client.get("/agent/v1/tasks/next", nonce="g" * 22).status_code == 204
    assert AgentNonce.objects.count() == 1
