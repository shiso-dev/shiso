"""Replacing an agent's key (agent-v1.md section 6.5): who may, with what proof, and what a key
that was already replaced can still do."""

import base64
import json
import logging
import threading
import time
from datetime import timedelta
from importlib import import_module
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.apps import apps
from django.db import connection, transaction
from django.utils import timezone

from base.audit.models import AuditEvent
from base.tests.agents_helpers import (
    MACHINE_ID,
    AgentClient,
    b64,
    error_of,
    public_b64,
    rotation,
    rotation_proof,
)
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.leases_helpers import race
from fleet.agents import services
from fleet.agents.models import Agent
from fleet.agents.protocol import valid_public_key

from .agents_helpers import make_agent, make_host

pytestmark = pytest.mark.django_db

ROTATE = "/agent/v1/keys/rotate"
NEXT = "/agent/v1/tasks/next"
P = 2**255 - 19
NEW = Ed25519PrivateKey.generate

# The eight points whose order divides 8, as y coordinates (RFC 7748, section 7 and RFC 8032): 1,
# -1, 0 and the two of order 8. A signature "by" one of them can be made without a private key.
Y8 = int.from_bytes(
    bytes.fromhex("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"), "little"
)
SMALL_ORDER = [
    b64((y | sign << 255).to_bytes(32, "little"))
    for y in (0, 1, P - 1, Y8, P - Y8)
    for sign in (0, 1)
]


def second_spellings(key: str) -> list[str]:
    """The other Base64 texts of the same 32 bytes: the last digit has two unused bits."""
    digits = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    last = digits.index(key[42])
    return [key[:42] + digits[last + i] + "=" for i in (1, 2, 3)]


def unchanged(agent: Agent, client: AgentClient) -> None:
    """The agent still has the key of `client`, and nothing was recorded."""
    agent.refresh_from_db()
    assert agent.public_key == public_b64(client.key)
    assert not AuditEvent.objects.filter(action="agent.key_rotated").exists()
    assert client.get(NEXT).status_code == 204


# --- the proof -----------------------------------------------------------------------------------


def test_a_renewal_without_proof_is_refused_and_the_key_stays():
    agent, client = make_agent()
    body = rotation(client, NEW())
    error_of(client.post(ROTATE, {"new_public_key": body["new_public_key"]}), 400, "schema_invalid")
    error_of(client.post(ROTATE, {**body, "proof": ""}), 400, "schema_invalid")
    error_of(client.post(ROTATE, {**body, "proof": None}), 400, "schema_invalid")
    error_of(client.post(ROTATE, {**body, "extra": 1}), 400, "schema_invalid")
    error_of(client.post(ROTATE, [body]), 400, "schema_invalid")
    unchanged(agent, client)


def test_a_proof_for_anything_else_is_refused_and_is_never_a_signature_error():
    agent, client = make_agent()
    other, _ = make_agent()
    new, third = NEW(), NEW()
    me, old, fresh = str(agent.pk), public_b64(client.key), public_b64(new)
    text = "\n".join(["shiso-agent-key-rotation-v1", me, old, fresh])
    proofs = {
        "by a third key": rotation_proof(third, me, old, fresh),
        "by the old key": rotation_proof(client.key, me, old, fresh),
        "for another agent": rotation_proof(new, str(other.pk), old, fresh),
        "for another old key": rotation_proof(new, me, public_b64(third), fresh),
        "for another new key": rotation_proof(new, me, old, public_b64(third)),
        "with a line feed at the end": b64(new.sign(f"{text}\n".encode())),
        "without the first line": b64(new.sign("\n".join([me, old, fresh]).encode())),
    }
    for what, proof in proofs.items():
        response = client.post(ROTATE, {"new_public_key": fresh, "proof": proof})
        assert response.status_code == 400, what
        error_of(response, 400, "bad_request")
    unchanged(agent, client)
    assert client.post(ROTATE, rotation(client, new)).status_code == 200  # the right one


def test_a_renewal_is_signed_by_the_current_key_only():
    agent, client = make_agent()
    _, neighbour = make_agent()
    new = NEW()
    body = rotation(client, new)
    error_of(AgentClient(client.keyid, new).post(ROTATE, body), 401, "invalid_signature")
    error_of(AgentClient(client.keyid, neighbour.key).post(ROTATE, body), 401, "invalid_signature")
    error_of(neighbour.post(ROTATE, body), 400, "bad_request")  # its own renewal, not its proof
    raw = client.api.generic(
        "POST", ROTATE, json.dumps(body), "application/json", HTTP_SHISO_AGENT_PROTOCOL="1"
    )
    error_of(raw, 401, "missing_signature")
    unchanged(agent, client)


def test_a_captured_renewal_cannot_be_used_again():
    agent, client = make_agent()
    new = NEW()
    body = rotation(client, new)
    assert client.post(ROTATE, body, nonce="k" * 22).status_code == 200
    error_of(client.post(ROTATE, body, nonce="k" * 22), 401, "invalid_signature")
    error_of(AgentClient(client.keyid, new).post(ROTATE, body), 400, "bad_request")
    agent.refresh_from_db()
    assert agent.public_key == public_b64(new)
    assert AuditEvent.objects.filter(action="agent.key_rotated").count() == 1


def test_after_a_renewal_only_the_new_key_works_on_every_endpoint():
    agent, old = make_agent()
    new = AgentClient(old.keyid)
    assert old.post(ROTATE, rotation(old, new.key)).status_code == 200
    beat = {
        "agent_version": "0.1.0", "machine_id": MACHINE_ID, "protocol": {"min": 1, "max": 1},
        "clock_skew_ms": 0, "unfinished": [],
    }  # fmt: skip
    task = "/agent/v1/tasks/11111111-1111-4111-8111-111111111111/result"
    error_of(old.get(NEXT), 401, "invalid_signature")
    error_of(old.get("/agent/v1/logs/next"), 401, "invalid_signature")
    error_of(old.post("/agent/v1/heartbeat", beat), 401, "invalid_signature")
    error_of(old.post(task, {}), 401, "invalid_signature")
    error_of(old.post(ROTATE, rotation(old, NEW())), 401, "invalid_signature")
    assert new.get(NEXT).status_code == 204
    assert new.post("/agent/v1/heartbeat", beat).status_code == 200


@pytest.mark.parametrize("whose", ["its own", "another agent's"])
@pytest.mark.parametrize("state", ["replaced agent", "renewed away"])
def test_a_renewal_to_a_key_that_was_in_use_is_refused(whose, state):
    agent, client = make_agent()
    retired = NEW()
    if state == "replaced agent":
        host = agent.host if whose == "its own" else make_host()
        make_agent(retired, host=host, revoked_at=timezone.now())
    elif whose == "its own":
        Agent.objects.filter(pk=agent.pk).update(previous_public_key=public_b64(retired))
    else:
        make_agent(previous_public_key=public_b64(retired))
    error_of(client.post(ROTATE, rotation(client, retired)), 400, "bad_request")
    unchanged(agent, client)
    assert client.post(ROTATE, rotation(client, NEW())).status_code == 200


def test_a_key_of_another_agent_is_refused_and_that_agent_is_unaffected():
    agent, client = make_agent()
    other, neighbour = make_agent()
    error_of(client.post(ROTATE, rotation(client, neighbour.key)), 400, "bad_request")
    unchanged(agent, client)
    unchanged(other, neighbour)


def test_an_agent_on_the_wrong_host_cannot_renew():
    agent, client = make_agent(wrong_host=True)
    error_of(client.post(ROTATE, rotation(client, NEW())), 403, "wrong_host")
    agent.refresh_from_db()
    assert agent.public_key == public_b64(client.key)


# --- which public keys count ---------------------------------------------------------------------


def test_a_key_has_one_spelling_and_weak_keys_are_refused():
    good = public_b64(NEW())
    assert valid_public_key(good)
    refused = [
        *second_spellings(good),
        *SMALL_ORDER,
        *(b64(y.to_bytes(32, "little")) for y in (P, P + 1, P + 5, 2**255 - 1)),
        *(b64((y | 1 << 255).to_bytes(32, "little")) for y in (P, P + 1, 2**255 - 1)),
    ]
    assert [key for key in refused if valid_public_key(key)] == []
    for spelling in second_spellings(good):  # the same key, so the check is about the text
        assert base64.b64decode(spelling) == base64.b64decode(good)


def test_renewal_and_enrolment_both_refuse_such_keys():
    agent, client = make_agent()
    body = rotation(client, NEW())
    host = make_host()
    _, token = services.issue_enrollment_token(make_admin(), host)
    fresh = AgentClient("enroll")
    enrol = {
        "token": token, "machine_id": MACHINE_ID, "agent_version": "0.1.0",
        "protocol": {"min": 1, "max": 1},
    }  # fmt: skip
    current, mine = public_b64(client.key), public_b64(fresh.key)
    for key in (*SMALL_ORDER, second_spellings(current)[0]):
        error_of(client.post(ROTATE, {**body, "new_public_key": key}), 400, "schema_invalid")
    for key in (*SMALL_ORDER, second_spellings(mine)[0]):
        error_of(
            fresh.post("/agent/v1/enroll", {**enrol, "public_key": key}), 400, "schema_invalid"
        )
    unchanged(agent, client)
    assert not Agent.objects.filter(host=host).exists()
    assert fresh.post("/agent/v1/enroll", {**enrol, "public_key": mine}).status_code == 200


def test_no_key_and_no_proof_is_written_anywhere(caplog):
    agent, client = make_agent()
    new = NEW()
    good, bad = rotation(client, new), rotation(client, NEW())
    bad["proof"] = good["proof"]
    with caplog.at_level(logging.DEBUG):
        answers = [client.post(ROTATE, bad), client.post(ROTATE, good), client.get(NEXT)]
    written = caplog.text + "".join(a.content.decode() for a in answers)
    written += json.dumps(list(AuditEvent.objects.values_list("detail", flat=True)))
    for secret in (public_b64(client.key), *good.values(), *bad.values()):
        assert secret not in written


# --- at the same moment --------------------------------------------------------------------------


def _behind_the_row(agent: Agent, first: Any, *others: Any) -> list[tuple[str, Any]]:
    """Run `first` in a transaction that ends only when every one of `others` waits for a lock."""
    held = threading.Event()

    def holder() -> Any:
        with transaction.atomic():
            Agent.objects.select_for_update().get(pk=agent.pk)
            value = first()
            held.set()
            waiting, until = 0, time.monotonic() + 20
            while waiting < len(others) and time.monotonic() < until:
                time.sleep(0.05)
                with connection.cursor() as cursor:
                    # Inside a transaction PostgreSQL answers with the first look again and again.
                    cursor.execute("SELECT pg_stat_clear_snapshot()")
                    cursor.execute(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                        " AND wait_event_type = 'Lock'"
                    )
                    waiting = cursor.fetchone()[0]
            assert waiting == len(others)
        return value

    def after(run: Any) -> Any:
        assert held.wait(20)
        return run()

    return race(holder, *[lambda run=run: after(run) for run in others])


def _send(client: AgentClient, body: dict[str, str]) -> Any:
    def send() -> tuple[int, str]:
        response = AgentClient(client.keyid, client.key).post(ROTATE, body)
        return response.status_code, response.json().get("error", {}).get("code", "")

    return send


@pytest.mark.django_db(transaction=True)
def test_two_renewals_signed_by_one_key_have_one_winner():
    agent, client = make_agent()
    sends = [_send(client, rotation(client, NEW())) for _ in range(2)]
    out = _behind_the_row(agent, lambda: None, *sends)
    assert {ok for ok, _ in out} == {"ok"}, out
    answers = sorted(value for _, value in out if value)
    assert answers == [(200, ""), (401, "invalid_signature")]
    assert AuditEvent.objects.filter(action="agent.key_rotated").count() == 1


@pytest.mark.django_db(transaction=True)
def test_a_revocation_wins_over_a_renewal_in_both_orders():
    admin = make_admin()
    agent, client = make_agent()
    new = NEW()
    out = _behind_the_row(
        agent,
        lambda: services.revoke_host(admin, agent.host) and None,
        _send(client, rotation(client, new)),
    )
    assert {ok for ok, _ in out} == {"ok"}, out
    assert [value for _, value in out if value] == [(401, "agent_revoked")]
    error_of(client.get(NEXT), 401, "agent_revoked")
    error_of(AgentClient(client.keyid, new).get(NEXT), 401, "invalid_signature")

    agent, client = make_agent()
    assert client.post(ROTATE, rotation(client, new)).status_code == 200
    services.revoke_host(admin, agent.host)
    error_of(client.get(NEXT), 401, "invalid_signature")
    error_of(AgentClient(client.keyid, new).get(NEXT), 401, "agent_revoked")


# --- a replaced key is used again ----------------------------------------------------------------


def _renewed(minutes_ago: int) -> tuple[Agent, AgentClient, AgentClient]:
    agent, old = make_agent()
    new = AgentClient(old.keyid)
    assert old.post(ROTATE, rotation(old, new.key)).status_code == 200
    since = timezone.now() - timedelta(minutes=minutes_ago)
    Agent.objects.filter(pk=agent.pk).update(key_set_at=since)
    return agent, old, new


def _uses() -> Any:
    return AuditEvent.objects.filter(action="agent.replaced_key_used")


def test_a_replaced_key_used_again_is_recorded_once_and_still_refused():
    agent, old, new = _renewed(11)
    plain = error_of(AgentClient(old.keyid).get(NEXT), 401, "invalid_signature")
    assert not _uses().exists()  # any other key is only refused
    for _ in range(5):
        assert error_of(old.get(NEXT), 401, "invalid_signature") == plain
    row = _uses().get()
    assert row.detail == {"host_id": agent.host_id, "agent_id": str(agent.pk)}
    assert row.actor_id is None
    agent.refresh_from_db()
    assert agent.replaced_key_used_at is not None
    assert new.get(NEXT).status_code == 204


def test_a_replaced_key_used_within_ten_minutes_of_the_renewal_is_not_recorded():
    agent, old, _ = _renewed(9)
    error_of(old.get(NEXT), 401, "invalid_signature")
    assert not _uses().exists()
    agent.refresh_from_db()
    assert agent.replaced_key_used_at is None


def test_a_request_out_of_the_time_window_or_to_a_revoked_agent_records_nothing():
    agent, old, _ = _renewed(11)
    late = int(time.time()) - 301
    error_of(old.get(NEXT, created=late), 401, "timestamp_out_of_window")
    services.revoke_host(make_admin(), agent.host)
    error_of(old.get(NEXT), 401, "invalid_signature")
    assert not _uses().exists()


def test_a_renewal_clears_the_note_and_the_audit_row_stays():
    agent, old, new = _renewed(11)
    error_of(old.get(NEXT), 401, "invalid_signature")
    assert new.post(ROTATE, rotation(new, NEW())).status_code == 200
    agent.refresh_from_db()
    assert agent.replaced_key_used_at is None
    assert _uses().count() == 1
    Agent.objects.filter(pk=agent.pk).update(key_set_at=timezone.now() - timedelta(minutes=11))
    error_of(old.get(NEXT), 401, "invalid_signature")  # two renewals back: not recognised
    assert _uses().count() == 1
    error_of(new.get(NEXT), 401, "invalid_signature")
    assert _uses().count() == 2


# --- the server's page ---------------------------------------------------------------------------


def _page(admin: Any, host: Any) -> Any:
    return api_as(admin).get(f"/api/v1/models/agents.host/{host.pk}").json()


def test_the_page_shows_since_when_the_key_is_used_and_a_replaced_key():
    admin = make_admin()
    agent, client = make_agent()
    host = agent.host
    created = _page(admin, host)["agent_key_since"]
    assert created is not None
    error_of(client.post(ROTATE, {"new_public_key": "x", "proof": "y"}), 400, "schema_invalid")
    assert _page(admin, host)["agent_key_since"] == created
    new = NEW()
    assert client.post(ROTATE, rotation(client, new)).status_code == 200
    page = _page(admin, host)
    assert page["agent_key_since"] > created and page["replaced_key_used"] is None
    Agent.objects.filter(pk=agent.pk).update(key_set_at=timezone.now() - timedelta(minutes=11))
    error_of(client.get(NEXT), 401, "invalid_signature")
    assert _page(admin, host)["replaced_key_used"] is not None
    # Enrolling again starts from a new agent, without the note.
    _, token = services.issue_enrollment_token(admin, host)
    fresh = AgentClient("enroll")
    body = {
        "token": token, "public_key": public_b64(fresh.key), "machine_id": MACHINE_ID,
        "agent_version": "0.1.0", "protocol": {"min": 1, "max": 1},
    }  # fmt: skip
    assert fresh.post("/agent/v1/enroll", body).status_code == 200
    page = _page(admin, host)
    assert page["replaced_key_used"] is None and page["agent_key_since"] is not None
    waiting = _page(admin, make_host())
    assert waiting["agent_key_since"] is None and waiting["replaced_key_used"] is None


def test_agents_from_before_get_the_time_of_their_enrolment():
    agent, _ = make_agent()
    before = timezone.now() - timedelta(days=40)
    Agent.objects.filter(pk=agent.pk).update(created_at=before)
    import_module("fleet.agents.migrations.0009_agent_key_dates").from_enrolment(apps, None)
    agent.refresh_from_db()
    assert agent.key_set_at == before
