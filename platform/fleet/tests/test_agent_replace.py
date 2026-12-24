"""A server is connected again as the same server (decision 0185): who may take over its identity,
and that nothing of the old agent works afterwards. `scripts/acceptance/install_again.sh` checks
the server's side, on real systemd hosts."""

import re
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.utils import timezone

from base.audit.models import AuditEvent
from base.tests.agents_helpers import MACHINE_ID, AgentClient, error_of, public_b64
from base.tests.agents_helpers import rotation as rotation_body
from base.tests.invitations_grants_helpers import make_admin
from fleet.agents import services, tasks
from fleet.agents.management.commands import ssh_install
from fleet.agents.models import Agent, EnrollmentToken, Host

from .agents_helpers import make_agent, make_host, make_task

pytestmark = pytest.mark.django_db

OTHER_MACHINE = "ab" * 16
INSTALL_SH = Path(services.__file__).parent / "scripts" / "install.sh"
OLD_SHISO = "https://old.example.com"


def command_for(host: Host) -> str:
    """The token of a new install command, made by an administrator."""
    return services.issue_enrollment_token(make_admin(), host)[1]


def enroll(
    raw: str, signer: Ed25519PrivateKey | None = None, machine_id: str = MACHINE_ID, **more: Any
) -> tuple[Any, AgentClient]:
    client = AgentClient("enroll", signer)
    body = {
        "token": raw, "public_key": public_b64(client.key), "machine_id": machine_id,
        "agent_version": "1.0.0", "protocol": {"min": 1, "max": 1}, **more,
    }  # fmt: skip
    return client.post("/agent/v1/enroll", body), client


def beat(client: AgentClient) -> Any:
    return client.post(
        "/agent/v1/heartbeat",
        {"agent_version": "1.0.0", "machine_id": MACHINE_ID, "protocol": {"min": 1, "max": 1},
         "clock_skew_ms": 0, "unfinished": []},
    )  # fmt: skip


def active(host: Host) -> list[Agent]:
    return list(Agent.objects.filter(host=host, revoked_at__isnull=True))


# --- attacks: who may take over a server ----


def test_a_command_used_twice_connects_one_agent():
    old, _ = make_agent()
    raw = command_for(old.host)
    first, winner = enroll(raw)
    assert first.status_code == 200, first.content
    error_of(enroll(raw)[0], 401, "invalid_enrollment_token")  # another key
    error_of(enroll(raw, winner.key, OTHER_MACHINE)[0], 401, "invalid_enrollment_token")
    assert [str(a.pk) for a in active(old.host)] == [first.json()["agent_id"]]


def test_the_repeat_after_a_lost_answer_gets_the_same_agent():
    old, _ = make_agent()
    raw = command_for(old.host)
    first, client = enroll(raw)
    again, _ = enroll(raw, client.key)
    assert (first.status_code, again.status_code) == (200, 200)
    assert first.json()["agent_id"] == again.json()["agent_id"]
    assert Agent.objects.filter(host=old.host).count() == 2
    assert AuditEvent.objects.filter(action="agent.reenrolled").count() == 1


def test_a_command_for_one_server_never_touches_another():
    mine, _ = make_agent()
    other, other_client = make_agent()
    response, _ = enroll(command_for(mine.host), machine_id=OTHER_MACHINE)
    assert response.status_code == 200
    other.host.refresh_from_db()
    assert active(other.host) == [other] and other.host.machine_id == MACHINE_ID
    assert beat(other_client).status_code == 200


def test_an_expired_command_leaves_the_old_agent_working():
    old, client = make_agent()
    raw = command_for(old.host)
    EnrollmentToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    error_of(enroll(raw)[0], 401, "invalid_enrollment_token")
    assert active(old.host) == [old] and beat(client).status_code == 200


def test_the_old_agent_is_refused_from_then_on_also_when_it_comes_back_later():
    old, client = make_agent()
    assert enroll(command_for(old.host))[0].status_code == 200
    error_of(beat(client), 401, "agent_revoked")
    error_of(client.get("/agent/v1/tasks/next"), 401, "agent_revoked")
    new_key = rotation_body(client, Ed25519PrivateKey.generate())
    error_of(client.post("/agent/v1/keys/rotate", new_key), 401, "agent_revoked")
    assert len(active(old.host)) == 1


def test_a_request_the_old_agent_had_open_returns_no_task():
    """It passed the check of its signature before the new agent enrolled."""
    old, _ = make_agent()
    make_task(old)
    assert enroll(command_for(old.host))[0].status_code == 200
    assert old.revoked_at is None  # as that request read it
    assert tasks.offer_next(old) is None


def test_work_the_old_agent_had_begun_stays_its_own():
    """Its answer comes too late, and the new agent is not given the order a second time."""
    old, client = make_agent()
    task = make_task(old)

    def report(state: str, seq: int, output: Any = None) -> Any:
        body = {"task_id": str(task.pk), "state": state, "output": output, "error_code": None}
        return client.post(f"/agent/v1/tasks/{task.pk}/result", {**body, "journal_seq": seq})

    assert [report("accepted", 1).status_code, report("started", 2).status_code] == [200, 200]
    response, _ = enroll(command_for(old.host))
    error_of(report("succeeded", 3, {}), 401, "agent_revoked")
    task.refresh_from_db()
    assert (task.agent, task.state) == (old, "started")
    assert tasks.offer_next(Agent.objects.get(pk=response.json()["agent_id"])) is None


@pytest.mark.parametrize("whose", ["same server", "another server"])
@pytest.mark.parametrize("state", ["active", "replaced agent", "renewed away"])
def test_a_key_an_agent_ever_had_is_refused(whose, state):
    leaked = Ed25519PrivateKey.generate()
    fields: dict[str, Any] = {}
    if state == "replaced agent":
        fields = {"revoked_at": timezone.now()}
    if state == "renewed away":
        fields = {"previous_public_key": public_b64(leaked)}
    holder, _ = make_agent(None if state == "renewed away" else leaked, **fields)
    host = holder.host if whose == "same server" else make_agent()[0].host
    before = active(host)
    raw = command_for(host)
    error_of(enroll(raw, leaked)[0], 400, "bad_request")
    assert active(host) == before
    # Somebody holds a token that works and a key that was in use: one row for each token says so.
    error_of(enroll(raw, leaked)[0], 400, "bad_request")
    row = AuditEvent.objects.get(action="agent.enrollment_refused")
    token = EnrollmentToken.objects.get(host=host)
    assert (row.outcome, row.actor, row.target_id) == ("denied", token.created_by, str(host.pk))
    assert row.detail == {
        "host_id": host.pk, "token_id": token.pk, "machine_id": MACHINE_ID,
        "reason": "key_used", "agent_id": str(holder.pk),
    }  # fmt: skip
    assert enroll(raw)[0].status_code == 200  # the token is not spent by it


def test_an_agent_that_knows_nothing_of_the_previous_address_enrols():
    """Exactly what agents sent before the field existed (protocol 1)."""
    old, _ = make_agent()
    client = AgentClient("enroll")
    body = {
        "token": command_for(old.host), "public_key": public_b64(client.key),
        "machine_id": MACHINE_ID, "agent_version": "0.9.0", "protocol": {"min": 1, "max": 1},
    }  # fmt: skip
    answer = client.post("/agent/v1/enroll", body)
    assert answer.status_code == 200
    assert beat(AgentClient(answer.json()["agent_id"], client.key)).status_code == 200


# --- where the server comes from ----


def test_the_previous_address_is_in_the_audit_row_and_nowhere_else():
    old, _ = make_agent()
    host = old.host
    assert enroll(command_for(host), previous_platform_url=OLD_SHISO)[0].status_code == 200
    row = AuditEvent.objects.get(action="agent.reenrolled")
    assert row.detail["previous_platform_url"] == OLD_SHISO
    assert row.detail["old_agent_id"] == str(old.pk)
    host.refresh_from_db()
    assert OLD_SHISO not in repr((host.__dict__, active(host)[0].__dict__))


def test_a_server_that_is_new_here_says_where_it_came_from():
    host = make_host()
    assert enroll(command_for(host), previous_platform_url=OLD_SHISO)[0].status_code == 200
    row = AuditEvent.objects.get(action="agent.enrolled")
    assert row.detail["previous_platform_url"] == OLD_SHISO


def test_no_previous_address_is_not_mentioned():
    assert enroll(command_for(make_host()))[0].status_code == 200
    assert "previous_platform_url" not in AuditEvent.objects.get(action="agent.enrolled").detail


@pytest.mark.parametrize("good", ["http://localhost:8000", "https://10.0.0.7:8443"])
def test_other_addresses_a_server_can_have(good):
    assert enroll(command_for(make_host()), previous_platform_url=good)[0].status_code == 200


@pytest.mark.parametrize(
    "bad",
    [
        OLD_SHISO + "/path", OLD_SHISO + "/", "https://me@old.example.com", OLD_SHISO + "\n",
        OLD_SHISO + "\nx", "https://<b>old</b>", "https://" + "a" * 300, "ftp://old.example.com",
        "http://old.example.com", "javascript:alert(1)", "", None, 7,
    ],
)  # fmt: skip
def test_a_previous_address_that_is_not_one_is_refused(bad):
    old, _ = make_agent()
    response, _ = enroll(command_for(old.host), previous_platform_url=bad)
    error_of(response, 400, "schema_invalid")
    assert active(old.host) == [old]


# --- the command ----


def test_ssh_install_passes_replace_on_and_only_when_asked():
    common: dict[str, Any] = {"sudo": True, "release_key": "A" * 43 + "="}
    assert "--replace" not in ssh_install.remote_command(OLD_SHISO, **common)
    assert " --replace" in ssh_install.remote_command(OLD_SHISO, replace=True, **common)


def test_the_file_with_the_agents_id_is_checked_before_it_is_written():
    """`identity <file>` prints both values only when each has its exact form."""
    found = re.search(r"^identity\(\) \{.*?^\}$", INSTALL_SH.read_text(), re.M | re.S)
    assert found, "identity is not in the installer"

    def identity(text: str) -> str:
        script = found[0] + '\nf=$(mktemp); cat >"$f"; identity "$f" || echo refused; rm "$f"'
        done = subprocess.run(["sh", "-c", script], input=text, capture_output=True, text=True)
        return done.stdout.strip()

    agent_id = "00000000-0000-4000-8000-00000000000a"
    good = f'{{"agent_id":"{agent_id}","machine_id":"{MACHINE_ID}"}}'
    assert identity(good + "\n") == good
    for bad in ("", "{}", good.replace("4000", "40x0"), good.replace(MACHINE_ID, "../x"),
                good + "\n" + good, "x" + good, good + "x"):  # fmt: skip
        assert identity(bad) == "refused", bad
