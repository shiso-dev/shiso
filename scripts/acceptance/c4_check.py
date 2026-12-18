"""Platform-side steps of scripts/acceptance/c4_adopt.sh, run inside the dev container (C4):

    c4_check.py adopt DEBIAN_HOST UBUNTU_HOST    PASS/FAIL lines
    c4_check.py seen HOST NAME                   "<last_seen epoch> <status>"
    c4_check.py rescan HOST BEFORE_EPOCH         PASS/FAIL lines
    c4_check.py schedule-count | schedule-trigger | schedule-delete
    c4_check.py secret FILE                      the secret in the audit table, with a control
    c4_check.py release HOST...                  un-adopt what the run adopted

It acts through the real API (DRF test client): the administrator is a4_admin's throwaway one; the
scoped adopter is a throwaway `c4-adopter` developer of the client "C4 Acme" whose role an
administrator would raise to adopt_inventory "assigned" (and discover_hosts, to review candidates);
the role's levels are put back when the step ends. Stub fixtures only.
"""

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import django

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "platform"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shiso.settings")
django.setup()

from a4_admin import admin_api  # noqa: E402
from django.conf import settings  # noqa: E402
from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402
from temporalio.client import Client as Temporal  # noqa: E402

from base.accounts.models import Grant, Role, RoleCapability, User  # noqa: E402
from base.audit.models import AuditEvent  # noqa: E402
from base.tenancy.models import Client, Environment, Project  # noqa: E402
from discovery.models import DriftProposal, Resource  # noqa: E402
from workflows.rescan import SCHEDULE_ID  # noqa: E402

CAPABILITIES = ("adopt_inventory", "discover_hosts")
failures = 0


def check(what: str, ok: bool) -> None:
    global failures
    failures += not ok
    print(("PASS  " if ok else "FAIL  ") + what)


def environment(name: str) -> Environment:
    client, _ = Client.objects.get_or_create(
        slug=name.lower().replace(" ", "-"), defaults={"name": name}
    )
    project, _ = Project.objects.get_or_create(client=client, name=f"{name} project")
    env, _ = Environment.objects.get_or_create(
        client=client, project=project, name=f"{name} staging", defaults={"kind": "staging"}
    )
    return env


def post(api: APIClient, resource: Resource, verb: str, body: dict[str, Any] | None = None) -> Any:
    return api.post(f"/api/v1/resources/{resource.pk}/{verb}", body or {}, format="json")


def find(host: int, kind: str, name: str) -> Resource:
    return Resource.objects.get(host_id=host, kind=kind, name=name)


def scoped_adopter() -> tuple[APIClient, dict[str, str]]:
    saved = dict(
        RoleCapability.objects.filter(
            role__key="developer", capability__in=CAPABILITIES
        ).values_list("capability", "level")
    )
    RoleCapability.objects.filter(role__key="developer", capability="adopt_inventory").update(
        level="assigned"
    )
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="all"
    )
    user, _ = User.objects.get_or_create(
        username="c4-adopter", defaults={"email": "c4@example.invalid"}
    )
    user.set_unusable_password()
    user.save()
    Grant.objects.get_or_create(
        user=user, role=Role.objects.get(key="developer"), client=environment("C4 Acme").client
    )
    api = APIClient(HTTP_HOST="localhost")
    api.force_authenticate(user)
    return api, saved


def adopt(debian: int, ubuntu: int) -> None:
    admin = admin_api()
    acme, beta = environment("C4 Acme"), environment("C4 Beta")
    dbs = {h: list(Resource.objects.filter(host_id=h, kind="database")) for h in (debian, ubuntu)}
    check(
        "candidates exist and nothing is adopted before the first accept",
        bool(dbs[debian])
        and not Resource.objects.filter(host_id__in=[debian, ubuntu], state="adopted").exists(),
    )
    beta_prod = find(debian, "database", "beta_prod")
    check(
        "the administrator assigns beta_prod (client B) to its environment",
        post(admin, beta_prod, "accept", {"environment": beta.pk}).status_code == 200,
    )

    api, saved = scoped_adopter()
    try:
        main = find(debian, "database", "acme_main")
        guessed = post(api, main, "accept", {"environment": beta.pk})
        missing = post(api, main, "accept", {"environment": 2_000_000_000})
        check(
            "a scoped adopter cannot assign to client B's environment by guessing its ID; "
            "the answer is that of an unknown environment",
            guessed.status_code == missing.status_code == 400 and guessed.json() == missing.json(),
        )
        check(
            "nothing changed after the refused attempt",
            find(debian, "database", "acme_main").state == "candidate",
        )
        check(
            "beta_prod by its ID is 404 for her, for every adoption verb",
            api.get(f"/api/v1/resources/{beta_prod.pk}").status_code == 404
            and all(
                post(api, beta_prod, v, {"environment": acme.pk}).status_code == 404
                for v in ("accept", "edit", "reject", "unadopt")
            ),
        )
        check(
            "she accepts her own databases into her own environment",
            all(
                post(
                    api, find(debian, "database", n), "accept", {"environment": acme.pk}
                ).status_code
                == 200
                for n in ("acme_main", "acme_staging")
            ),
        )
        listed = []
        next_page = f"/api/v1/resources?host={debian}&page_size=100"
        while next_page:
            response = api.get(next_page)
            assert response.status_code == 200, response.content
            page = response.json()
            listed.extend(page["results"])
            next_page = page["next"]
        names = {r["name"] for r in listed}
        runtime = next(r for r in listed if r["name"] == "odoo19.service")
        check(
            "she does not see client B's database, nor its filestore, on the shared F2 runtime",
            "beta_prod" not in names
            and "/var/lib/odoo19/filestore/beta_prod" not in names
            and "beta_prod" not in runtime["derived"]["databases"],
        )
        check(
            "but not a host-level runtime",
            post(api, find(debian, "runtime", "odoo19.service"), "accept").status_code == 403,
        )
    finally:
        for capability, level in saved.items():
            RoleCapability.objects.filter(role__key="developer", capability=capability).update(
                level=level
            )
    plain = APIClient(HTTP_HOST="localhost")
    plain.force_authenticate(User.objects.get(username="c4-adopter"))
    check(
        "with the role back to adopt_inventory none she can accept nothing",
        post(plain, find(debian, "database", "beta_prod"), "reject").status_code == 403,
    )

    failed = 0
    for host in (debian, ubuntu):
        for r in Resource.objects.filter(host_id=host, state="candidate").order_by("kind", "id"):
            body = (
                {"environment": (beta if r.name.startswith("beta") else acme).pk}
                if r.kind == "database"
                else {}
            )
            failed += post(admin, r, "accept", body).status_code != 200
    check("the administrator accepts every other candidate of F1-F6", failed == 0)
    check(
        "nothing is left as a candidate on either host",
        not Resource.objects.filter(host_id__in=[debian, ubuntu], state="candidate").exists(),
    )

    f2 = find(debian, "runtime", "odoo19.service").derived
    check(
        "F2: a shared runtime with both clients in its affected scope",
        f2["shared"] is True
        and f2["clients"] == sorted([acme.client_id, beta.client_id])
        and f2["affected_scope"] == ["acme_main", "acme_staging", "beta_prod"],
    )
    one = Resource.objects.filter(host_id=debian, kind="runtime", derived__shared=False).count()
    check("runtimes that serve one client are not shared", one >= 1)

    bad = []
    for r in Resource.objects.filter(host_id__in=[debian, ubuntu], state="adopted"):
        caps = admin.get(f"/api/v1/resources/{r.pk}").json()["capabilities"]
        if caps["observe"]["state"] != "enabled" or any(
            v["state"] == "enabled" for k, v in caps.items() if k != "observe"
        ):
            bad.append(r.name)
    check("observe is enabled on every adopted resource and nothing else is ever enabled", not bad)
    rt = find(debian, "runtime", "odoo18.service")
    caps = admin.get(f"/api/v1/resources/{rt.pk}").json()["capabilities"]
    check(
        "a systemd runtime: restart and backup-side states carry a reason and a milestone",
        caps["restart"]["state"] == "available"
        and caps["restart"]["milestone"] == "M06"
        and caps["deploy"]["state"] in ("available", "unsupported")
        and caps["deploy"]["reason"],
    )
    erp19 = Resource.objects.filter(host_id=debian, kind="runtime", name="erp19/odoo").first()
    if erp19 is not None:  # F4: the image name does not say the edition
        before = admin.get(f"/api/v1/resources/{erp19.pk}").json()["capabilities"]["deploy"][
            "state"
        ]
        post(admin, erp19, "edit", {"corrections": {"edition": "enterprise", "version": "19.0"}})
        row = admin.get(f"/api/v1/resources/{erp19.pk}").json()
        check(
            "F4: the operator sets the unknown edition; the scan's value stays as evidence",
            before == "unsupported"
            and row["capabilities"]["deploy"]["state"] == "available"
            and row["corrections"]["edition"] == "enterprise"
            and row["attributes"]["edition"]["value"] == "unknown",
        )


def rescan(host: int, before: float) -> None:
    shop = find(host, "runtime", "shop/odoo")  # its container was stopped between the scans
    odoo18 = find(host, "runtime", "odoo18.service")  # its configuration was edited
    open_ = DriftProposal.objects.filter(resource=odoo18, state="open")
    check("the scheduled re-scan updated last_seen", shop.last_seen.timestamp() > before)
    check("and the container State of the stopped service", shop.status.get("state") != "running")
    check("both runtimes are still adopted", shop.state == odoo18.state == "adopted")
    check(
        "the changed port is an open drift proposal and the adopted resource still says 8069",
        any("http_port" in p.changes for p in open_) and odoo18.attributes["http_port"] == "8069",
    )


def secret_in_audit(secret: str) -> None:
    """The planted secret is in no audit row; the same search finds one planted in a row."""
    events = AuditEvent.objects.filter(action__startswith="discovery.")
    check(
        "adoption wrote audit rows to search", events.filter(action__contains="_accepted").exists()
    )
    check(
        "no audit row holds the planted secret",
        not any(secret in str(r) for r in AuditEvent.objects.values()),
    )
    with transaction.atomic():
        AuditEvent.objects.create(action="c4.control", target_type="x", target_id=secret[:100])
        found = any(secret in str(r) for r in AuditEvent.objects.values())
        transaction.set_rollback(True)
    check("control: the same search finds a secret planted in an audit row", found)


async def _handle() -> Any:
    client = await Temporal.connect(
        settings.TEMPORAL_ADDRESS, namespace=settings.TEMPORAL_NAMESPACE
    )
    return client, client.get_schedule_handle(SCHEDULE_ID)


async def schedule(command: str) -> None:
    client, handle = await _handle()
    if command == "count":
        print(sum([1 async for s in await client.list_schedules() if s.id == SCHEDULE_ID]))
    elif command == "trigger":
        await handle.trigger()
    else:
        await handle.delete()


def main(argv: list[str]) -> int:
    command, args = argv[0], argv[1:]
    if command == "adopt":
        adopt(int(args[0]), int(args[1]))
    elif command == "seen":
        row = Resource.objects.get(host_id=int(args[0]), name=args[1])
        state = row.status.get("active_state") or row.status.get("state")
        print(f"{row.last_seen.timestamp()} {state}")
    elif command == "rescan":
        rescan(int(args[0]), float(args[1]))
    elif command.startswith("schedule-"):
        asyncio.run(schedule(command.removeprefix("schedule-")))
    elif command == "secret":
        secret_in_audit(Path(args[0]).read_text("utf-8").strip())
    elif command == "release":
        api = admin_api()
        for r in Resource.objects.filter(host_id__in=[int(a) for a in args], state="adopted"):
            post(api, r, "unadopt")
    else:
        raise SystemExit(__doc__)
    return failures


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    raise SystemExit(1 if main(sys.argv[1:]) else 0)
