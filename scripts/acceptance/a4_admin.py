"""Platform-side steps of scripts/acceptance/a4_enrolment.sh, run inside the dev container:

    python scripts/acceptance/a4_admin.py CMD ...

It acts as an administrator through the real admin API (DRF test client, in process), so hosts,
tokens and revocations take the same path as an operator's calls. The administrator is a
throwaway `a4-e2e-admin` with an unusable password that can never sign in; it exists so the live
authority checks (administrator grant plus MFA) pass. Output is one line per command; the only
secret it prints is the enrolment token, which the caller keeps in a shell variable.

    new-host NAME           create a host and a token:        "<host id> <token>"
    new-token HOST [--expired]  another token for the host:   "<token>"
    status HOST             "<state> <machine_id> <agent status> <agent id>"
    revoke HOST             revoke through POST /api/v1/hosts/<id>/revoke
    audit HOST              the host's audit actions, oldest first
    old-key HOST            put the agent's previous key back, as a restored backup does
    agent HOST              "version=.. protocol=.. last_seen_seconds_ago=.."  (A7)
    issue HOST TYPE [K=V..] issue a task to the host's agent under its own lease: "<task id>"  (A7)
    task ID                 "<state> <status> <agent_version of the output or ->"  (A7)
    output ID               the stored output of a succeeded task, as JSON  (C2)
    secret-scan FILE        rows holding the secret in FILE, per table: "AgentTask=0 ..."  (C2)
    history HOST            every task of the host with its recorded transitions  (A7)
    scan HOST               start a host.discover operation through POST /api/v1/operations  (C3)
    scan-state OP           "<operation state> <scan state> partial=<0/1> reason=<text>"  (C3)
    secret-scan-all FILE    the secret in FILE across EVERY platform table, counts only  (C3)
    inventory HOST          "<kind>|<name>|<state>" per resource of the host, sorted  (C3)
    adopt HOST NAME         mark the resource adopted (adoption proper is C4)  (C3)
    drift HOST NAME ATTR    "<open proposals> <value of ATTR> <state> <changed attributes>"  (C3)
"""

import json
import os
import sys
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import django

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "platform"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shiso.settings")
django.setup()

from allauth.mfa.models import Authenticator  # noqa: E402
from allauth.mfa.totp.internal.auth import generate_totp_secret  # noqa: E402
from allauth.mfa.utils import encrypt  # noqa: E402
from django.apps import apps as django_apps  # noqa: E402
from django.db import transaction  # noqa: E402
from django.db.models import Q  # noqa: E402
from django.utils import timezone  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from base.accounts.models import ADMINISTRATOR, Grant, Role, User  # noqa: E402
from base.audit.models import AuditEvent  # noqa: E402
from base.configuration.models import Setting  # noqa: E402
from discovery.models import Resource, Scan  # noqa: E402
from fleet.agents.models import Agent, AgentTask, AgentTaskResult, EnrollmentToken, Host  # noqa: E402
from fleet.agents.tasks import OBSERVATION_TYPES, issue_task  # noqa: E402
from fleet.operations import leases  # noqa: E402
from fleet.operations.models import Operation  # noqa: E402

USERNAME = "a4-e2e-admin"


def admin_api() -> APIClient:
    user = User.objects.filter(username=USERNAME).first()
    if user is None:
        user = User.objects.create_user(USERNAME, f"{USERNAME}@example.invalid", None)
        Grant.objects.create(user=user, role=Role.objects.get(key=ADMINISTRATOR))
        secret = generate_totp_secret()
        Authenticator.objects.create(
            user=user, type=Authenticator.Type.TOTP, data={"secret": encrypt(secret)}
        )
    api = APIClient(HTTP_HOST="localhost")  # an ALLOWED_HOSTS entry
    api.force_authenticate(user)
    return api


def checked(response: Any) -> dict[str, Any]:
    if response.status_code >= 300:
        raise SystemExit(f"API answered {response.status_code}: {response.content[:200]!r}")
    body: dict[str, Any] = response.json()
    return body


def new_token(api: APIClient, host: int, expired: bool = False) -> str:
    body = checked(api.post(f"/api/v1/hosts/{host}/enrollment-tokens", {}, format="json"))
    if expired:
        EnrollmentToken.objects.filter(host_id=host, used_at=None).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
    return str(body["token"])


def new_host(api: APIClient, args: list[str]) -> None:
    host = checked(api.post("/api/v1/hosts", {"name": args[0]}, format="json"))["id"]
    print(host, new_token(api, host))


def token(api: APIClient, args: list[str]) -> None:
    print(new_token(api, int(args[0]), expired="--expired" in args))


def status(api: APIClient, args: list[str]) -> None:
    host = checked(api.get(f"/api/v1/hosts/{args[0]}"))
    agent = host["agent"] or {}
    print(host["state"], host["machine_id"] or "-", agent.get("status", "-"), agent.get("id", "-"))


def revoke(api: APIClient, args: list[str]) -> None:
    print(checked(api.post(f"/api/v1/hosts/{args[0]}/revoke", {}, format="json"))["state"])


def audit(api: APIClient, args: list[str]) -> None:
    host = int(args[0])
    agent_ids = [str(a) for a in Agent.objects.filter(host_id=host).values_list("pk", flat=True)]
    events = AuditEvent.objects.filter(
        Q(target_type="agents.host", target_id=str(host))
        | Q(target_type="agents.agent", target_id__in=agent_ids)
    ).order_by("pk")
    for event in events:
        print(event.action, event.outcome)


def old_key(api: APIClient, args: list[str]) -> None:
    agent = Agent.objects.get(host_id=int(args[0]), revoked_at__isnull=True)
    Agent.objects.filter(pk=agent.pk).update(
        public_key=agent.previous_public_key, previous_public_key=""
    )
    print(agent.public_key)


def agent_line(api: APIClient, args: list[str]) -> None:
    """The active agent as the platform sees it."""
    agent = Agent.objects.filter(host_id=int(args[0]), revoked_at=None).get()
    age = (timezone.now() - agent.last_seen).total_seconds() if agent.last_seen else -1
    print(
        f"version={agent.agent_version} protocol={agent.protocol_min}-{agent.protocol_max} "
        f"last_seen_seconds_ago={age:.0f}"
    )


def issue(api: APIClient, args: list[str]) -> None:
    """A task the way the workflow makes it: its own operation and lease."""
    host, task_type = int(args[0]), args[1]
    document = {k: int(v) if v.isdigit() else v for k, v in (a.split("=", 1) for a in args[2:])}
    user = User.objects.get(username=USERNAME)
    operation = Operation.objects.create(
        principal=user, action_type="noop.echo", action_version=1,
        idempotency_key=uuid.uuid4().hex, request_hash="x", targets=[],
    )  # fmt: skip
    resource = f"host:{host}"
    generation = 0
    if task_type not in OBSERVATION_TYPES:
        generation = leases.acquire(operation, [resource], timedelta(minutes=20))[resource]
    task = issue_task(
        agent=Agent.objects.get(host_id=host, revoked_at=None), operation=operation,
        step_id="step-1", type=task_type, type_version=1, args=document, resource=resource,
        fencing_generation=generation, authority_ref="approval:1", ttl=timedelta(minutes=30),
    )  # fmt: skip
    print(task.pk)


def task_line(api: APIClient, args: list[str]) -> None:
    """`<state> <status> <output agent_version or ->`."""
    task = AgentTask.objects.get(pk=args[0])
    done = task.results.filter(state="succeeded").first()
    version = ((done.output or {}).get("agent_version", "-")) if done else "-"
    print(task.state, task.status, version)


def output(api: APIClient, args: list[str]) -> None:
    """The output the platform stored for a succeeded task, as JSON."""
    done = AgentTask.objects.get(pk=args[0]).results.filter(state="succeeded").first()
    print(json.dumps(done.output if done else None, sort_keys=True))


def secret_scan(api: APIClient, args: list[str]) -> None:
    """Rows holding the secret in the file ARGS[0]: counts only."""
    secret = Path(args[0]).read_text("utf-8").strip()
    for model in (AgentTask, AgentTaskResult, AuditEvent, Operation):
        rows = sum(secret in str(row) for row in model.objects.values())
        print(f"{model.__name__}={rows}")


def scan(api: APIClient, args: list[str]) -> None:
    """The way an operator starts a scan: an operation on a host target."""
    body = {
        "action_type": "host.discover", "action_version": 1, "arguments": {},
        "targets": [{"type": "host", "id": int(args[0])}],
    }  # fmt: skip
    response = api.post(
        "/api/v1/operations", body, format="json", HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex
    )
    print(checked(response)["id"])


def scan_state(api: APIClient, args: list[str]) -> None:
    operation = Operation.objects.get(pk=args[0])
    scan = Scan.objects.filter(operation=operation).first()
    print(
        operation.state, scan.state if scan else "-",
        f"partial={int(scan.partial) if scan else 0}", f"reason={scan.reason if scan else ''}",
    )  # fmt: skip


def secret_scan_all(api: APIClient, args: list[str]) -> None:
    """Every model of the platform; counts, never the secret."""
    secret = Path(args[0]).read_text("utf-8").strip()
    hits = {
        m._meta.label: n
        for m in django_apps.get_models()
        if (n := sum(secret in str(row) for row in m.objects.values()))
    }
    control = False  # the search finds a secret in a row of a table it covers (then undone)
    with transaction.atomic():
        Host.objects.create(name=secret[:100], created_by=User.objects.get(username=USERNAME))
        control = any(secret in str(row) for row in Host.objects.values())
        transaction.set_rollback(True)
    tables = len(django_apps.get_models())
    print(f"tables={tables} rows_with_secret={sum(hits.values())} control={int(control)}")


def adopt(api: APIClient, args: list[str]) -> None:
    """Adoption proper is C4; this marks a resource as adopted."""
    Resource.objects.filter(host_id=int(args[0]), name=args[1]).update(state="adopted")


def drift(api: APIClient, args: list[str]) -> None:
    """`<open proposals> <attribute> <state> <proposed attribute changes>`."""
    row = Resource.objects.get(host_id=int(args[0]), name=args[1])
    proposals = row.proposals.filter(state="open")
    changes = sorted({k for p in proposals for k in p.changes})
    print(proposals.count(), row.attributes.get(args[2]), row.state, ",".join(changes) or "-")


def inventory(api: APIClient, args: list[str]) -> None:
    for r in Resource.objects.filter(host_id=int(args[0])).order_by("kind", "name"):
        print(f"{r.kind}|{r.name}|{r.state}")


def history(api: APIClient, args: list[str]) -> None:
    """Every task of the host and its recorded transitions, oldest first."""
    for task in AgentTask.objects.filter(agent__host_id=int(args[0])).order_by("issued_at", "pk"):
        steps = ",".join(f"{r.state}#{r.journal_seq}" for r in task.results.order_by("journal_seq"))
        print(task.pk, task.type, task.status, steps)


def setting(api: APIClient, args: list[str]) -> None:
    """Change a setting as the administrator does: `setting <key> <value>`."""
    pk = Setting.objects.get(key=args[0]).pk
    checked(
        api.patch(f"/api/v1/models/configuration.setting/{pk}", {"value": args[1]}, format="json")
    )


COMMANDS = {
    "setting": setting,
    "new-host": new_host,
    "new-token": token,
    "status": status,
    "revoke": revoke,
    "audit": audit,
    "old-key": old_key,
    "agent": agent_line,
    "issue": issue,
    "task": task_line,
    "output": output,
    "secret-scan": secret_scan,
    "scan": scan,
    "scan-state": scan_state,
    "secret-scan-all": secret_scan_all,
    "adopt": adopt,
    "drift": drift,
    "inventory": inventory,
    "history": history,
}


def main(argv: list[str]) -> None:
    command, args = argv[0], argv[1:]
    api = admin_api()
    if command not in COMMANDS:
        raise SystemExit(__doc__)
    COMMANDS[command](api, args)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
