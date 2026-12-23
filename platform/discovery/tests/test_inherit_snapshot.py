"""MOD2 part inherit: what the environment, client, host and audit outputs show, for five people.

Taken from the hook code before model inheritance replaced it (`SHISO_WRITE_SNAPSHOT=1` rewrites
`base/tests/data/inherit_snapshot.json`), so a test can show nothing changed. Ids and times vary
per run, so they are replaced by their order of appearance. It flushes the
database first, so a used database gives the same result.
"""

import json
import os
import re
from pathlib import Path
from typing import Any, cast

import pytest
from django.core.management import call_command

from base.accounts.models import Grant, Role, User
from base.audit import services as audit
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.m02_world import World
from discovery.tests.m02_world import world as world  # noqa: PLC0414

pytestmark = pytest.mark.django_db
FILE = Path(__file__).parents[2] / "base/tests/data/inherit_snapshot.json"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TIMES = re.compile(r"(_at|key_since|last_seen|first_seen|expires|created|modified)$")


def people(w: World) -> dict[str, User]:
    def staff(name: str, role: str) -> User:
        user = make_user(name)
        Grant.objects.create(user=user, role=Role.objects.get(key=role), client_id=w.a.client["id"])
        return user

    service = User.objects.create(
        username="snap-svc", is_service_account=True, service_account_owner=w.admin, is_active=True
    )
    Grant.objects.create(
        user=service, role=Role.objects.get(key="developer"), client_id=w.a.client["id"]
    )
    return {
        "administrator": make_admin("snap-admin"),
        "developer": staff("snap-dev", "developer"),
        "functional_consultant": staff("snap-fc", "functional_consultant"),
        "nobody": make_user("snap-nobody"),
        "service_account": service,
    }


UUIDS: dict[str, str] = {}


def clean(value: Any, tag: str) -> Any:
    if isinstance(value, dict):
        return {k: ("<time>" if TIMES.search(k) else clean(v, tag)) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v, tag) for v in value]
    if isinstance(value, str):
        return UUID.sub(
            lambda m: UUIDS.setdefault(m.group(), f"<uuid {len(UUIDS) + 1}>"),
            value.replace(tag, "TAG"),
        )
    return value


def audit_keys() -> dict[str, list[str]]:
    """What redaction keeps for every event key, given a detail that holds every key."""
    universe = {key for keys in audit.detail_keys().values() for key in keys}
    detail = {key: 1 for key in universe}
    return {action: sorted(audit._redact(action, detail)) for action in sorted(audit.detail_keys())}


def take(w: World) -> dict[str, Any]:
    UUIDS.clear()
    a, b = w.a, w.b
    urls = {
        "environment_list": "/api/v1/models/tenancy.environment/?page_size=50&ordering=id",
        "environment_a": f"/api/v1/models/tenancy.environment/{a.envs['staging']['id']}",
        "environment_b": f"/api/v1/models/tenancy.environment/{b.envs['staging']['id']}",
        "client_list": "/api/v1/models/tenancy.client/?page_size=50&ordering=id",
        "host_list": f"/api/v1/models/agents.host/?page_size=50&ordering=id&search={w.tag}",
        "host_group_client": (
            f"/api/v1/models/agents.host/?page_size=50&group_by=client&search={w.tag}"
        ),
        "host_a": f"/api/v1/models/agents.host/{a.host['id']}",
        "host_b": f"/api/v1/models/agents.host/{b.host['id']}",
        "operation_audit": f"/api/v1/operations/{a.operation_id}/audit-events?page_size=50",
    }
    audit.record(
        None,
        "discovery.scan_recorded",
        ("discovery.scan", str(a.scan_id)),
        detail={"scan_id": a.scan_id, "partial": False, "password": "x"},
    )
    result: dict[str, Any] = {"audit_keys": audit_keys(), "people": {}}
    for name, user in people(w).items():
        client = api_as(user)
        seen: dict[str, Any] = {}
        for key, url in urls.items():
            response = client.get(url)
            body = (
                response.json()
                if response.get("Content-Type", "").startswith("application")
                else None
            )
            if isinstance(body, dict) and ("results" in body or "groups" in body):
                body = {k: v for k, v in body.items() if k not in {"count", "next", "previous"}}
                if key.endswith("_list"):  # other tests may leave rows; only this world's count
                    body["results"] = [r for r in body["results"] if w.tag in json.dumps(r)]
            seen[key] = {"status": response.status_code, "body": body}
        result["people"][name] = seen
    return cast(dict[str, Any], clean(result, w.tag))


ID_FIELDS = {"host", "client", "sole_client", "project", "environment", "scan", "scan_id"}


def ordered(
    value: Any, seen: dict[str, dict[Any, int]] | None = None, key: str = "", path: str = ""
) -> Any:
    """Replace each id-like integer by its order of first appearance in its own numbering: a
    record's own `id` is numbered by where it sits (its path), a reference by its field name.
    Two tables whose ids happen to coincide must not share a numbering, or the result would
    depend on how far each table's id sequence has run. A group's `value` is a client id; -1
    stands for "several" and stays."""
    seen = {} if seen is None else seen
    if isinstance(value, dict):
        group = {"count", "label", "value"} <= value.keys()
        return {
            k: ordered(v, seen, "client" if group and k == "value" else k, f"{path}/{k}")
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [ordered(v, seen, key, path) for v in value]
    if isinstance(value, str) and UUID.fullmatch(value):
        return seen.setdefault("uuid", {}).setdefault(value, len(seen.get("uuid", {})) + 1)
    if (
        isinstance(value, int)
        and value > 0
        and (key in ID_FIELDS or key.endswith(("_id", "_ids")) or key == "id")
    ):
        space = path if key == "id" else key
        return seen.setdefault(space, {}).setdefault(value, len(seen.get(space, {})) + 1)
    return value


@pytest.fixture
def empty_database(transactional_db: None) -> None:
    """Rows other tests left would shift the order the ids are numbered in: start from a flushed
    database (the flush reloads the data files), and flush again when the test ends."""
    call_command("flush", interactive=False, verbosity=0)


def test_outputs_are_what_the_hooks_gave(empty_database: None, world: World) -> None:
    snapshot = ordered(take(world))
    text = json.dumps(snapshot, indent=1, sort_keys=True, default=str) + "\n"
    if os.environ.get("SHISO_WRITE_SNAPSHOT"):
        FILE.write_text(text, encoding="utf-8")
    assert text == FILE.read_text(encoding="utf-8")
