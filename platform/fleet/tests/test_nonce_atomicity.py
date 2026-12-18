"""A3: the nonce record is atomic across connections (agent-v1.md section 4.4, step 9).

Its own file on purpose: a transactional test flushes the database, wiping the seeded roles, and
pytest-django runs transactional tests in file order. Anything sorted before
`test_invitations_grants.py` would break that test, which expects the roles to be there.
"""

from typing import Any

import pytest
from rest_framework.test import APIClient

from base.tests.agents_helpers import signed_headers
from base.tests.leases_helpers import race

from .agents_helpers import make_agent


@pytest.mark.django_db(transaction=True)
def test_concurrent_replays_of_one_request_have_exactly_one_winner():
    agent, client = make_agent()
    headers: dict[str, Any] = signed_headers(
        client.key, str(agent.pk), "GET", "/agent/v1/tasks/next", nonce="c" * 22
    )

    def send() -> int:
        response = APIClient().generic("GET", "/agent/v1/tasks/next", "", "", **headers)
        return int(response.status_code)

    out = race(*[send] * 8)
    assert sorted(value for _, value in out) == [204] + [401] * 7


@pytest.mark.django_db(transaction=True)
def test_two_inserts_of_one_nonce_at_once_have_exactly_one_winner():
    from fleet.agents.nonces import record_nonce

    out = race(*[lambda: record_nonce("agent-nonce:race")] * 8)
    assert sorted(value for _, value in out) == [False] * 7 + [True]
