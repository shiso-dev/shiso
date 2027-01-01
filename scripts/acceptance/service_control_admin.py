"""Platform-side steps of scripts/acceptance/service_control.sh, run inside the dev container:

    new-host                       "<host id> <enrolment token>"
    adopt HOST DATABASE=KIND ...   a client and an environment per database, all adopted:
                                   "<database>=<environment id>"
    scan HOST                      a scan through the API, waited for: "<state>"
    request VERB ENVIRONMENT       "<operation id> <state>", or "refused <why>"
    approve OPERATION              approve it with a fresh two-step code: "<state>"
    wait OPERATION                 until it ends: "<state>|<step states>|<what the steps said>"
    shown HOST RUNTIME             the state the service's page shows

Everything goes through the real API (DRF test client, in process) as a4_admin's throwaway
administrator, except waiting, which reads the state.
"""

import sys
import time
import uuid
from typing import Any

from a4_admin import USERNAME, admin_api, checked  # sets Django up
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import format_hotp_value, hotp_value
from allauth.mfa.utils import decrypt

from base.tenancy.models import Client, Environment, Project
from discovery.models import Resource
from fleet.agents.models import AgentTaskResult
from fleet.operations.models import Operation

MODELS = "/api/v1/models"
ENDED = ("succeeded", "failed", "needs_attention", "canceled", "rejected")


def post(path: str, body: dict[str, Any]) -> Any:
    return admin_api().post(
        f"{MODELS}/{path}", body, format="json", HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex
    )


def new_host() -> None:
    host = checked(post("agents.host/", {"name": "service-control"}))["id"]
    token = checked(post(f"agents.host/{host}/actions/enrollment-tokens", {}))["token"]
    print(host, token)


def adopt(host: str, *databases: str) -> None:
    """Every database is of a client of its own, so a shared service is shared between clients."""
    for wanted in databases:
        name, kind = wanted.split("=")
        client = Client.objects.create(name=f"Client {name}", slug=name.replace("_", "-"))
        project = Project.objects.create(client=client, name=name)
        env = Environment.objects.create(client=client, project=project, name=name, kind=kind)
        database = Resource.objects.get(host_id=host, kind="database", name=name)
        accept = f"discovery.resource/{database.pk}/actions/accept"
        checked(post(accept, {"environment": env.pk}))
        print(f"{name}={env.pk}")
    for runtime in Resource.objects.filter(host_id=host, kind="runtime"):
        if runtime.relations_out.filter(kind="serves").exists():
            checked(post(f"discovery.resource/{runtime.pk}/actions/accept", {}))


def operation(action: str, target: str, pk: str) -> Any:
    return post(
        "operations.operation/",
        {"action_type": action, "action_version": 1, "arguments": {},
         "targets": [{"type": target, "id": int(pk)}]},
    )  # fmt: skip


def request(verb: str, environment: str) -> None:
    response = operation(f"core.service.{verb}", "environment", environment)
    if response.status_code == 400:
        print("refused", response.content.decode())
        return
    body = checked(response)
    print(body["id"], body["state"])


def ended(pk: str) -> dict[str, Any]:
    deadline = time.monotonic() + 400
    while Operation.objects.get(pk=pk).state not in ENDED and time.monotonic() < deadline:
        time.sleep(1)
    return checked(admin_api().get(f"{MODELS}/operations.operation/{pk}"))


def scan(host: str) -> None:
    print(ended(checked(operation("host.discover", "host", host))["id"])["state"])


def wait(pk: str) -> None:
    detail = ended(pk)
    said = [step["message"] for step in detail["steps"] if "message" in step]
    for result in AgentTaskResult.objects.filter(task__operation=pk, state="succeeded"):
        said += [str((result.output or {}).get(key, "")) for key in ("result", "check")]
    states = ",".join(step["state"] for step in detail["steps"])
    print(detail["state"], states, "; ".join(filter(None, said)), sep="|")


def approve(pk: str) -> None:
    device = Authenticator.objects.get(user__username=USERNAME, type=Authenticator.Type.TOTP)
    secret = decrypt(device.data["secret"])
    if (left := 30 - time.time() % 30) < 10:  # a code that ends before it is checked is refused
        time.sleep(left)
    code = format_hotp_value(hotp_value(secret, int(time.time()) // 30))
    body = {"plan_revision": 1, "code": code}
    print(checked(post(f"operations.operation/{pk}/actions/approve", body))["state"])


def shown(host: str, runtime: str) -> None:
    pk = Resource.objects.get(host_id=host, kind="runtime", name=runtime).pk
    print(checked(admin_api().get(f"{MODELS}/discovery.resource/{pk}"))["status"]["state"])


COMMANDS = {
    "new-host": new_host,
    "adopt": adopt,
    "scan": scan,
    "request": request,
    "approve": approve,
    "wait": wait,
    "shown": shown,
}

if __name__ == "__main__":
    COMMANDS[sys.argv[1]](*sys.argv[2:])
