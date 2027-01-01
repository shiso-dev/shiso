"""Load tests: fill an installation with realistic data, and N agents that work with it
(AR65, decision 0170). A measurement, not a gate: CI only tests that a small one works.

Run from a checkout, inside the dev container, against a database of your own whose name starts
with `shiso_load` (docs/development.md, "Load tests", says how to make one):

    python scripts/fleet_load.py seed --agents 500              # as the owner of the schema
    python platform/manage.py runserver 127.0.0.1:8099 --noreload      # in another shell
    python scripts/fleet_load.py run --url http://127.0.0.1:8099 --seconds 300
    python scripts/fleet_load.py size                           # storage per sample batch

`seed` fills every table back to its retention setting. The data ends at the moment it is made, so
make it again right before a session of runs. One operation of each kind on each server runs through
SHISO's own code; PostgreSQL then repeats its rows into the past. The keys of the agents and the
passwords of the people go to a JSON file that only you can read.
"""

import argparse
import base64
import contextlib
import hashlib
import http.client
import itertools
import json
import os
import random
import re
import secrets
import statistics
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import urlsplit

from django.db import transaction
from django.db.models import F
from django.utils import timezone

KEYS = Path(os.environ.get("SHISO_LOAD_KEYS", "/tmp/fleet-load-keys.json"))
COMPONENTS = '("@method" "@request-target" "content-digest" "shiso-agent-protocol")'
SAMPLE_ENTRIES = 60  # about 6 KB: what 200 metric values of {"n": "cpu.load1", "v": 0.42} weigh


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def sign(key, keyid: str, method: str, target: str, body: bytes) -> dict[str, str]:
    digest = f"sha-256=:{b64(hashlib.sha256(body).digest())}:"
    params = (
        f'{COMPONENTS};created={int(time.time())};keyid="{keyid}";alg="ed25519"'
        f';nonce="{secrets.token_urlsafe(16)}";tag="shiso-agent-v1"'
    )
    base = "\n".join(
        [
            f'"@method": {method}',
            f'"@request-target": {target}',
            f'"content-digest": {digest}',
            '"shiso-agent-protocol": 1',
            f'"@signature-params": {params}',
        ]
    )
    return {
        "Content-Digest": digest,
        "Shiso-Agent-Protocol": "1",
        "Signature-Input": f"sig1={params}",
        "Signature": f"sig1=:{b64(key.sign(base.encode()))}:",
        "Content-Type": "application/json",
    }


# ---- seed: an installation with its history ----

PREFIX = "shiso_load"  # the only databases `seed` writes to
CLIENTS, PEOPLE = 60, 25
CLIENTS_PER_PERSON = 10  # a person who is no administrator has the role for this many clients
# What people start on one server: about 0.26 a day, so 128 a day at 500 servers (16 an hour for a
# working day of 8 hours). Scans and restarts stand in for deploys and backups.
PERSON_OPERATIONS = {"restart": 8, "scan": 8, "failed scan": 80}  # days between two of a kind
INCIDENT_EVERY_DAYS = 7  # on one server
NOTES = 5  # in the chatter of each environment
NONCES = 240  # live ones of one agent: its requests in the 700 s they are kept
GIB = 1024**3
# Values as SQL over `w`, a slow wave from 0 to 1, all below the thresholds of the alert rules. The
# disk does not grow, or its forecast would open an incident. A metric without a line: not measured.
VALUES = {
    "host.cpu_permille": "100 + 400 * w",
    "host.load1_centi": "50 + 200 * w",
    "host.load5_centi": "50 + 150 * w",
    "host.load15_centi": "50 + 100 * w",
    "host.mem_total_bytes": f"{8 * GIB}",
    "host.mem_used_bytes": f"{3 * GIB} + {2 * GIB} * w",
    "host.mem_available_bytes": f"{5 * GIB} - {2 * GIB} * w",
    "host.swap_used_bytes": "0",
    "host.disk_total_bytes": f"{200 * GIB}",
    "host.disk_used_bytes": f"{80 * GIB}",
    "host.disk_free_bytes": f"{120 * GIB}",
    "host.inodes_used_permille": "120",
    "host.disk_read_bps": "1000000 * w",
    "host.disk_write_bps": "2000000 * w",
    "host.net_in_bps": "500000 * w",
    "host.net_out_bps": "900000 * w",
    "host.uptime_s": "extract(epoch FROM t) - 1600000000",
    "host.processes": "180 + 40 * w",
    "host.open_files": "4000 + 3000 * w",
    "host.agent_queue": "0",
    "host.agent_rss_bytes": "20000000 + 5000000 * w",
    "probe.state": "1",
    "probe.restarts": "0",
    "probe.memory_bytes": "600000000 + 400000000 * w",
    "probe.http_status": "200",
    "probe.http_ms": "80 + 200 * w",
    "probe.tcp_ok": "1",
    "probe.tcp_ms": "1 + 4 * w",
    "probe.check_ok": "1",
    "platform.database_bytes": f"{4 * GIB} + {GIB} * w",
}
MODULES = 200  # in the commit of each project, as a repository with OCA modules has them
# Tables that stay empty, and why. Every other table of SHISO has a row after a seed.
EMPTY = {
    "accounts_user_groups": "Django's groups: SHISO gives roles",
    "accounts_user_user_permissions": "Django's permissions: SHISO gives roles",
    "auth_group": "Django's groups: SHISO gives roles",
    "backup_backupcopy": "the load data has no storage destination, so no backup has a copy",
    "auth_group_permissions": "Django's groups: SHISO gives roles",
    "configuration_settingvalue": "no setting of SHISO has a value of its own for a record yet",
    "discovery_placename": "every Odoo of the load data runs on the server of its PostgreSQL",
    "mail_attachment": "its file is on the disk of the server, which a database seed cannot fill",
    "source_forgottencopy": "one row per deleted repository, until its copy is gone too",
}


def setup_django() -> None:
    import django

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platform"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shiso.settings")
    django.setup()


def refusal(database: str, servers: int) -> str:
    """Why `seed` may not write to this database; empty when it may."""
    if not database.startswith(PREFIX):
        return (
            f"Refused: the database is called {database!r}. The seed only fills a database made "
            f"for load tests, whose name starts with {PREFIX}."
        )
    if servers:
        return f"Refused: {database!r} already holds {servers} server(s). Make a new database."
    return ""


def write_keys(content: dict[str, Any]) -> None:
    """The agents' private keys and the people's passwords: for the owner of the file only. An old
    file goes first, since opening it would keep its rights (or follow a link)."""
    KEYS.unlink(missing_ok=True)
    with os.fdopen(os.open(KEYS, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(content, file)


def sql(text: str, *params: Any) -> list[tuple[Any, ...]]:
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(text, params or None)
        return list(cursor.fetchall()) if cursor.description else []


@contextlib.contextmanager
def at(moment: datetime) -> Iterator[None]:
    """Run the product's own code at a moment of the past; each look at the clock is 0.2 s later."""
    ticks = itertools.count()
    with patch("django.utils.timezone.now", lambda: moment + timedelta(seconds=0.2 * next(ticks))):
        yield


def kept(setting: str, days: int | None) -> int:
    """Days of history for a table: its retention and one more, which is due for pruning."""
    from base.configuration.values import settings_value

    full = int(settings_value(setting)) + 1
    return min(full, days) if days else full


def tables() -> set[str]:
    from django.apps import apps

    return {m._meta.db_table for m in apps.get_models(include_auto_created=True)}


def empty_tables() -> list[str]:
    return [t for t in sorted(tables()) if not sql(f'SELECT 1 FROM "{t}" LIMIT 1')]


def sizes() -> list[tuple[str, int, int]]:
    """Table, rows, bytes with indexes; the largest first. Partitions count for their table."""
    found = []
    for table in tables():
        size = sql(
            "SELECT pg_total_relation_size(%s) + coalesce(sum(pg_total_relation_size(relid)), 0)"
            " FROM pg_partition_tree(%s) WHERE isleaf",
            f'"{table}"', f'"{table}"',
        )  # fmt: skip
        found.append((table, sql(f'SELECT count(*) FROM "{table}"')[0][0], int(size[0][0])))
    return sorted(found, key=lambda row: -row[2])


def make_people(began: datetime) -> tuple[list[Any], list[dict[str, str]]]:
    """The people, two of them administrators, each with a password and a two-step secret."""
    from allauth.account.models import EmailAddress
    from allauth.mfa.models import Authenticator
    from allauth.mfa.totp.internal.auth import generate_totp_secret
    from allauth.mfa.utils import encrypt

    from base.accounts.models import Grant, Role, User
    from base.tracking import track

    roles = list(Role.objects.order_by("pk"))
    administrator = next(role for role in roles if role.key == "administrator")
    others = [role for role in roles if role != administrator]
    people, entries = [], []
    for n in range(PEOPLE):
        role = administrator if n < 2 else others[n % len(others)]
        password, secret = secrets.token_urlsafe(16), generate_totp_secret()
        name = f"load-{n + 1:02d}"
        user = User.objects.create_user(name, f"{name}@load.invalid", password, date_joined=began)
        track(user, people[0] if people else user)
        people.append(user)
        entries.append(
            {"username": name, "password": password, "totp": secret, "role": role.key}
        )  # fmt: skip
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        # in bulk: a saved one writes the audit row of somebody adding it
        Authenticator.objects.bulk_create(
            [Authenticator(user=user, type="totp", data={"secret": encrypt(secret)})]
        )
        if n < 2:
            Grant.objects.create(user=user, role=role)
    return people, entries


def make_clients(people: list[Any], entries: list[dict[str, str]]) -> list[Any]:
    """The clients with a contact and a project each, and the other people's grants on them."""
    from base.accounts.models import Grant, Role
    from base.tenancy.models import Client, ClientContact, Project
    from base.tracking import track

    projects = []
    for n in range(1, CLIENTS + 1):
        client = Client.objects.create(name=f"Client {n:02d}", slug=f"client-{n:02d}")
        track(client, people[0])
        ClientContact.objects.create(
            client=client, name="Contact", email=f"contact@client-{n:02d}.invalid"
        )
        project = Project.objects.create(client=client, name="Odoo")
        track(project, people[0])
        projects.append(project)
    roles = {role.key: role for role in Role.objects.all()}
    Grant.objects.bulk_create(
        Grant(user=user, role=roles[entry["role"]], client=projects[(n + k * 6) % CLIENTS].client)
        for n, (user, entry) in enumerate(zip(people, entries, strict=True))
        if n >= 2
        for k in range(CLIENTS_PER_PERSON)
    )
    return projects


def run_steps(
    operation: Any, agent: Any, steps: list[dict[str, Any]], fail: bool
) -> dict[str, Any]:
    """The operation's tasks, offered to and answered by its agent; the last one fails on request.
    Returns the last output."""
    from base.tests.discovery_ingest_helpers import outputs
    from fleet.agents import steps as agent_steps
    from fleet.agents import tasks

    examples = outputs("debian", "odoo_files-mirrored")
    output: dict[str, Any] = {}
    for step in steps:
        task = agent_steps.ensure_task(operation, **step)
        tasks.offer_next(agent)
        bad = fail and step is steps[-1]
        output = {} if bad else examples.get(step["task_type"], {"active_state": "active"})
        for seq, state in enumerate(("accepted", "started", "failed" if bad else "succeeded"), 1):
            ended = seq == 3
            body = {
                "task_id": str(task.pk), "state": state, "journal_seq": seq,
                "output": output if ended and not bad else None,
                "error_code": "timeout" if bad and ended else None,
            }  # fmt: skip
            tasks.record_result(agent, str(task.pk), body)
        agent_steps.release_if_clean(task, agent_steps.verdict(task))
    return output


def close(operation: Any, result: dict[str, Any] | None) -> None:
    """The end of an operation, as the workflow's `finish` writes it; no result: it failed."""
    from base.accounts.services import system_actor
    from base.audit import services as audit
    from fleet.operations import services
    from fleet.operations.models import Operation, OutboxEvent

    if result is None:
        services.transition(operation, "failed")
        audit.record(
            system_actor(), "operation.failed", operation, outcome="failed",
            client=services.audit_client(operation), detail={"reason": "timeout"},
        )  # fmt: skip
    else:
        Operation.objects.filter(pk=operation.pk).update(result=result)
        services.transition(operation, "verifying")
        services.transition(operation, "succeeded")
    OutboxEvent.objects.filter(operation=operation).update(delivered_at=F("created_at"), attempts=1)


def scan(principal: Any, agent: Any, key: str, moment: datetime, fail: bool = False) -> Any:
    """One scan of the agent's server through the product's own code."""
    from discovery import scans
    from fleet.operations import services

    with at(moment):
        operation, _ = services.create_operation(
            principal, action_type="host.discover", action_version=1, arguments={},
            targets=[{"type": "host", "id": agent.host_id}], idempotency_key=key,
        )  # fmt: skip
        services.transition(operation, "running")
        run_steps(operation, agent, scans.begin_scan(operation), fail)
        scans.finish_scan(operation, "discover.edge failed: timeout" if fail else "")
        operation.refresh_from_db()
        close(operation, None if fail else operation.result)
    return operation


def restart(people: list[Any], agent: Any, environment: Any, copies: int, moment: datetime) -> Any:
    """One approved restart of a production service. Its lease gets a generation above those of the
    `copies` that `copy_history` makes of it."""
    from fleet.operations import services
    from fleet.operations.actions import ACTIONS
    from fleet.operations.approvals import approval_lifetime
    from fleet.operations.models import Approval, ResourceFence

    action, targets = (
        ACTIONS["core.service.restart"],
        [{"type": "environment", "id": environment.pk}],
    )
    with at(moment):
        operation, _ = services.create_operation(
            people[0], action_type="core.service.restart", action_version=action.version,
            arguments={}, targets=targets, idempotency_key=str(uuid.uuid4()),
        )  # fmt: skip
        steps = [
            {k: step[k] for k in ("step_id", "task_type", "args", "resource", "host_id")}
            for step in action.plan(targets, {}, people[0])
        ]
        plan = services.latest_revision(operation)
        # the row itself: `approve_operation` wants a live two-step code for production
        Approval.objects.create(
            operation=operation, plan_revision=plan, plan_digest=plan.digest, approver=people[1],
            approved_at=moment, expires_at=moment + approval_lifetime(),
        )  # fmt: skip
        services.transition(operation, "queued", people[1])
        services.transition(operation, "running")
        for step in steps:
            ResourceFence.objects.create(resource=step["resource"], generation=copies + 1)
        close(operation, run_steps(operation, agent, steps, fail=False))
    return operation


def make_servers(
    count: int, people: list[Any], projects: list[Any], began: datetime, days: int
) -> tuple[list[dict[str, str]], list[tuple[Any, timedelta]]]:
    """The servers with their agents, environments and adopted inventory. Returns the agents' keys
    and, for `copy_history`, one operation of each kind on each server with its interval."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from base.accounts.services import system_actor
    from base.tenancy.models import Environment
    from base.tracking import track
    from discovery import rescan
    from discovery.adoption import change_resource
    from discovery.models import Resource
    from fleet.agents.models import Agent, EnrollmentToken
    from fleet.agents.services import create_host
    from fleet.operations.models import Operation
    from monitoring.probes import probe_list

    admin, keys, templates = people[0], [], []
    for n in range(count):
        key, machine = Ed25519PrivateKey.generate(), uuid.uuid4().hex
        public = b64(key.public_key().public_bytes_raw())
        project = projects[n % CLIENTS]
        with at(began):
            host = create_host(admin, f"load-{n + 1:04d}", "Hall 1", "Example hosting")
            host.machine_id, host.state, host.enrolled_at = machine, "enrolled", began
            host.save()
            track(host, None)
            agent = Agent.objects.create(
                host=host, public_key=public, agent_version="0.1.0", protocol_min=1,
                protocol_max=1, last_seen=timezone.now(),
            )  # fmt: skip
            EnrollmentToken.objects.create(
                host=host, token_hash=secrets.token_hex(32), created_by=admin, used_at=began,
                agent=agent, public_key=public, machine_id=machine,
            )  # fmt: skip
        keys.append(
            {"agent": str(agent.pk), "machine_id": machine, "key": b64(key.private_bytes_raw())}
        )
        scan(admin, agent, str(uuid.uuid4()), began + timedelta(minutes=1))
        with at(began + timedelta(minutes=5)):
            wanted = [
                ("acme_prod", "odoo18.service", "production"),
                ("shop", "shop/odoo", "staging"),
            ]
            for database, service, kind in wanted[: 1 + n % 2]:
                environment = Environment.objects.create(
                    project=project, client=project.client, kind=kind,
                    name=f"{kind.capitalize()} {n + 1:04d}",
                )  # fmt: skip
                track(environment, admin)
                found = Resource.objects.filter(host=host)
                data = {"environment": environment.pk}
                change_resource(admin, found.get(kind="database", name=database).pk, "accept", data)
                change_resource(admin, found.get(kind="runtime", name=service).pk, "accept", {})
        probe_list(agent)  # gives each environment its slot
        now = timezone.now()
        slot = (int(now.timestamp()) - 120 - rescan.offset(host.pk)) // rescan.slot_seconds()
        due = datetime.fromtimestamp(slot * rescan.slot_seconds() + rescan.offset(host.pk), UTC)
        done = scan(system_actor(), agent, f"{rescan.PREFIX}{host.pk}:{slot}", due)
        templates.append((done, rescan.rescan_interval()))
        production = Environment.objects.get(project=project, name=f"Production {n + 1:04d}")
        for place, (what, every) in enumerate(PERSON_OPERATIONS.items()):
            # spread over the interval, but inside the first day and a half of the history
            hours = 1 + (n * 7 + place * 5) % (min(every, days) * 24 - 12)
            moment = now - timedelta(hours=hours)
            if what == "restart":
                made = restart(people, agent, production, days // every + 1, moment)
            else:
                made = scan(admin, agent, str(uuid.uuid4()), moment, fail=what == "failed scan")
            templates.append((made, timedelta(days=every)))
    Operation.objects.filter(updated_at__gt=timezone.now()).update(updated_at=timezone.now())
    return keys, templates


def copy_rules(outputs_from: datetime, system_from: datetime, system: int) -> dict[str, Any]:
    """Every table that hangs off an operation: which rows belong to one, and which columns differ
    in a copy (`r` the row, `c` the copy). Dates move by themselves; a new `id` is given."""
    task = "md5(r.{}::text || ':' || c.n)::uuid"
    old, new = "c.op::text", "c.new_op::text"
    own = "SELECT r.*, r.operation_id AS op FROM {} r JOIN load_template USING (operation_id)"
    of = {"operation_id": "c.new_op"}
    scan_id = (
        "CASE WHEN r.{0} ? 'scan_id'"
        " THEN jsonb_set(r.{0}, '{{scan_id}}', to_jsonb(c.new_scan)) ELSE r.{0} END"
    )
    return {
        "operations_operation": (
            "SELECT r.*, r.id AS op FROM operations_operation r"
            " JOIN load_template ON operation_id = r.id",
            {
                "id": "c.new_op",
                "idempotency_key": "CASE WHEN c.rescan THEN 'rescan:' ||"
                " split_part(r.idempotency_key, ':', 2) || ':' ||"
                " split_part(r.idempotency_key, ':', 3)::bigint - c.n ELSE c.new_op::text END",
                "result": scan_id.format("result"),
            },
            "",
        ),
        "operations_operationtarget": (own, of, ""),
        "operations_planrevision": (own, of, ""),
        "operations_approval": (
            own,
            of | {"plan_revision_id": "(SELECT p.id FROM operations_planrevision p"
                  " WHERE p.operation_id = c.new_op AND p.number = 1)"},
            "",
        ),
        "operations_outboxevent": (
            own, of | {"payload": f"replace(r.payload::text, {old}, {new})::jsonb"}, "",
        ),
        "operations_resourcelease": (own, of | {"generation": "r.generation - c.n"}, ""),
        "agents_agenttask": (
            own,
            of | {
                "id": task.format("id"),
                "fencing_generation": "greatest(0, r.fencing_generation - c.n)",
                "authority_ref": "CASE WHEN r.authority_ref LIKE 'approval:%' THEN 'approval:' ||"
                " (SELECT a.id FROM operations_approval a WHERE a.operation_id = c.new_op)"
                f" ELSE replace(r.authority_ref, {old}, {new}) END",
            },
            "",
        ),
        "agents_agenttaskresult": (
            "SELECT r.*, t.operation_id AS op FROM agents_agenttaskresult r"
            " JOIN agents_agenttask t ON t.id = r.task_id JOIN load_template USING (operation_id)",
            {
                "task_id": task.format("task_id"),
                "output": f"CASE WHEN r.received_at - c.shift >= '{outputs_from}'"
                " THEN r.output END",
            },
            "",
        ),
        "discovery_scan": (own, of | {"id": "c.new_scan"}, ""),
        "audit_auditevent": (
            "SELECT r.*, coalesce(o.operation_id, s.operation_id) AS op FROM audit_auditevent r"
            " LEFT JOIN load_template o ON r.target_type = 'operations.operation'"
            " AND r.target_id = o.operation_id::text"
            " LEFT JOIN load_template s ON r.target_type = 'discovery.scan'"
            " AND r.target_id = s.scan_id::text"
            " WHERE coalesce(o.operation_id, s.operation_id) IS NOT NULL",
            {
                "target_id": "CASE r.target_type WHEN 'discovery.scan' THEN c.new_scan::text"
                f" ELSE {new} END",
                "detail": scan_id.format("detail"),
            },
            # what SHISO itself did is kept for a shorter time than what people did
            f"WHERE coalesce(r.actor_id, {system}) <> {system}"
            f" OR r.occurred_at - c.shift >= '{system_from}'",
        ),
    }  # fmt: skip


def copy_history(
    templates: list[tuple[Any, timedelta]],
    rescan_days: int,
    person_days: int,
    rules: dict[str, Any],
) -> None:
    """Repeat each operation back to the end of its keep period, and a re-scan also forward to this
    minute, with every row that hangs off it. A day at a time, oldest first: one statement for all
    would keep the foreign key check of every row in memory."""
    sql(
        "CREATE TEMP TABLE load_template (operation_id uuid PRIMARY KEY, scan_id bigint,"
        " idx bigint, at timestamptz, every double precision, oldest timestamptz, rescan boolean)"
    )
    start = timezone.now()
    for idx, (operation, every) in enumerate(templates):
        is_rescan = operation.idempotency_key.startswith("rescan:")
        sql(
            "INSERT INTO load_template SELECT o.id, s.id, %s, o.created_at, %s, %s, %s"
            " FROM operations_operation o LEFT JOIN discovery_scan s ON s.operation_id = o.id"
            " WHERE o.id = %s",
            idx, every.total_seconds(),
            start - timedelta(days=rescan_days if is_rescan else person_days), is_rescan,
            operation.pk,
        )  # fmt: skip
    inserts = []
    for number, (table, (rows, changed, where)) in enumerate(rules.items()):
        source = f"load_rows_{number}"
        sql(f"CREATE TEMP TABLE {source} AS {rows.format(table)}")
        names, values = [], []
        for name, kind in sql(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position", table
        ):  # fmt: skip
            if name == "id" and "id" not in changed:
                continue
            names.append(f'"{name}"')
            moves = kind == "timestamp with time zone"
            values.append(changed.get(name, f'r."{name}" - c.shift' if moves else f'r."{name}"'))
        inserts.append(
            f"INSERT INTO {table} ({', '.join(names)}) SELECT {', '.join(values)}"
            f" FROM load_copy c JOIN {source} r ON r.op = c.op {where}"
        )
    sql(
        "CREATE TEMP TABLE load_copy (op uuid, new_op uuid, n bigint, shift interval,"
        " new_scan bigint, rescan boolean)"
    )
    first_id = sql("SELECT coalesce(max(id), 0) + 1 FROM discovery_scan")[0][0]
    lowest = -10_000  # a copy after its template has a negative number, and still a new scan id
    day = start - timedelta(days=max(rescan_days, person_days))
    ended = False
    while not ended:
        now = timezone.now()
        until = min(day + timedelta(days=1), now)
        ended = until == now  # not `day < now`: the clock would always be a little ahead
        with transaction.atomic():
            sql("TRUNCATE load_copy")
            sql(
                "INSERT INTO load_copy SELECT operation_id,"
                " md5(operation_id::text || ':' || n)::uuid, n, n * every * interval '1 second',"
                " CASE WHEN scan_id IS NOT NULL THEN %s + (n - %s) * %s + idx END, rescan"
                " FROM load_template, LATERAL generate_series("
                "  floor(extract(epoch FROM at - %s) / every)::bigint + 1,"
                "  floor(extract(epoch FROM at - greatest(oldest, %s)) / every)::bigint) n"
                " WHERE n > 0 OR (rescan AND n < 0)",
                first_id, lowest, len(templates), until, day,
            )  # fmt: skip
            sql("SET CONSTRAINTS ALL IMMEDIATE")
            for insert in inserts:
                sql(insert)
        day = until
    sql(
        "SELECT setval(pg_get_serial_sequence('discovery_scan', 'id'), max(id)) FROM discovery_scan"
    )
    # the inventory was seen by the newest re-scan
    for table, seen in (
        ("discovery_resource", ", last_seen = newest.finished_at"),
        ("discovery_relation", ""),
    ):
        sql(
            f"UPDATE {table} r SET last_scan_id = newest.id{seen} FROM ("
            " SELECT DISTINCT ON (s.host_id) s.host_id, s.id, s.finished_at FROM discovery_scan s"
            " JOIN operations_operation o ON o.id = s.operation_id"
            " WHERE o.idempotency_key LIKE 'rescan:%' ORDER BY s.host_id, s.started_at DESC"
            ") newest JOIN discovery_scan before ON before.host_id = newest.host_id"
            " WHERE r.last_scan_id = before.id"
        )
    for name in ("load_template", "load_copy", *(f"load_rows_{n}" for n in range(len(rules)))):
        sql(f"DROP TABLE {name}")


def cells(kind: int, wave: str) -> str:
    """The values of one row, in the order of the catalogue."""
    from monitoring import catalogue

    keys = {position: key for key, position in catalogue.positions(kind).items()}
    values = [VALUES.get(keys.get(n, ""), "NULL") for n in range(max(keys) + 1)]
    return f"ARRAY[{', '.join(re.sub(r'\bw\b', wave, value) for value in values)}]::real[]"


def make_samples(first: date, averages: bool) -> None:
    """The samples of each day since `first`, or the averages of each closed one, in the partitions
    made for them. The schema's owner may make a partition of a past day; `prune` may not."""
    from fleet.agents.services import sample_interval
    from monitoring import catalogue, partitions
    from monitoring.models.metric import SubjectKind

    table = partitions.AVERAGE if averages else partitions.RAW
    every = timedelta(minutes=5) if averages else sample_interval()
    subjects = {
        SubjectKind.HOST: ("SELECT id AS subject, host_id AS n FROM agents_agent", every),
        SubjectKind.ENVIRONMENT: (
            "SELECT lpad(to_hex(environment_id), 32, '0')::uuid AS subject, environment_id AS n"
            " FROM monitoring_probeslot WHERE slot = 0",
            every,
        ),
        SubjectKind.PLATFORM: (
            f"SELECT '{uuid.UUID(int=0)}'::uuid AS subject, 0 AS n",
            timedelta(hours=1),
        ),
    }
    today, day = timezone.now().astimezone(UTC).date(), first
    last = today + timedelta(days=62 if averages else partitions.DAYS_AHEAD)
    while day <= last:
        start = day.replace(day=1) if averages else day
        if start not in partitions.existing(table):
            sql("SELECT shiso_prune_create_partition(%s, %s)", table, start)
        if day < today or (day == today and not averages):
            low = datetime.combine(day, datetime.min.time(), UTC)
            high = min(low + timedelta(days=1), timezone.now()) - timedelta(seconds=1)
            for kind, (rows, step) in subjects.items():
                wide = catalogue.width(kind)
                if averages:
                    columns = "bucket_at, layout, avg, min, max, n"
                    values = (
                        f"t, {catalogue.LAYOUT}, {cells(kind, 'x.w')},"
                        f" {cells(kind, '(x.w * 0.9)')},"
                        f" {cells(kind, '(x.w * 1.1)')}, array_fill(5::smallint, ARRAY[{wide}])"
                    )
                else:
                    columns = "received_at, agent_at, layout, v"
                    values = f"t, t, {catalogue.LAYOUT}, {cells(kind, 'x.w')}"
                sql(
                    f"INSERT INTO {table} (subject_kind, subject_id, {columns})"
                    f" SELECT {int(kind)}, s.subject, {values} FROM ({rows}) s,"
                    " generate_series(%s::timestamptz, %s, %s) t,"
                    " LATERAL (SELECT (1 + sin(extract(epoch FROM t) / 13751 + s.n)) / 2 AS w) x",
                    low, high, step,
                )  # fmt: skip
        day += timedelta(days=1)


def make_incidents(people: list[Any], days: int, sent_days: int, told_days: int) -> None:
    """Recovered incidents with their messages, and what the chatter keeps of them."""
    from base.accounts.services import system_actor
    from monitoring.models import AlertRule, Channel

    rule = AlertRule.objects.get(event_type="disk_usage_high")
    channel = Channel.objects.get(kind="in_app")
    now, admins = timezone.now(), [p.pk for p in people[:2]]
    sql(
        "INSERT INTO monitoring_incident (rule_id, host_id, state, severity, subject, count,"
        " opened_at, last_seen_at, acknowledged_note, recovered_at, during_maintenance)"
        " SELECT %s, h.id, 'recovered', %s, h.name || ': ' || %s, 20, t, t + interval '20 minutes',"
        " '', t + interval '23 minutes', false"
        " FROM (SELECT *, row_number() OVER (ORDER BY id) - 1 AS n FROM agents_host) h,"
        " generate_series(0, %s, %s) d, LATERAL (SELECT %s::timestamptz"
        " - make_interval(days => d, hours => (1 + h.n * 37 %% %s)::int) AS t) x WHERE t >= %s"
        " ORDER BY t",
        rule.pk, rule.severity, rule.label, days, INCIDENT_EVERY_DAYS, now,
        INCIDENT_EVERY_DAYS * 24, now - timedelta(days=days),
    )  # fmt: skip
    sql(
        "INSERT INTO monitoring_delivery (channel_id, incident_id, message_kind, recipient_user_id,"
        " state, attempts, last_error, created_at, sent_at)"
        " SELECT %s, i.id, k.kind, p, 'sent', 1, '', k.at, k.at FROM monitoring_incident i,"
        " LATERAL (VALUES ('opened', i.opened_at), ('recovered', i.recovered_at)) k(kind, at),"
        " unnest(%s::bigint[]) p WHERE k.at >= %s",
        channel.pk, admins, now - timedelta(days=sent_days),
    )  # fmt: skip
    # The email queue keeps what it sent for 30 days (`base.mail_queue_retention_days`).
    sql(
        "INSERT INTO mail_server_outgoingmail (address, source, priority, state, attempts,"
        " last_error, message_id, created_at, stopped_at)"
        " SELECT u.email, '', 1, 'sent', 1, '',"
        " '<' || i.id || '.' || k.kind || '.' || u.id || '@load.example>', k.at, k.at"
        " FROM monitoring_incident i,"
        " LATERAL (VALUES ('opened', i.opened_at), ('recovered', i.recovered_at)) k(kind, at),"
        " accounts_user u WHERE u.id = ANY(%s::bigint[]) AND k.at >= %s",
        admins, now - timedelta(days=30),
    )  # fmt: skip
    sql(
        "INSERT INTO mail_message (model, record_id, author_id, kind, body, created_at)"
        " SELECT 'monitoring.incident', i.id, %s, 'tracking', k.body, k.at"
        " FROM monitoring_incident i,"
        " LATERAL (VALUES ('Created', i.opened_at),"
        " ('Changed: state', i.recovered_at)) k(body, at)",
        system_actor().pk,
    )
    sql(
        "INSERT INTO mail_trackingvalue (message_id, field, field_type, old, new)"
        " SELECT id, 'state', 'choice', '\"open\"', '\"recovered\"' FROM mail_message"
        " WHERE model = 'monitoring.incident' AND body = 'Changed: state'"
    )
    sql(
        "INSERT INTO mail_message (model, record_id, author_id, kind, body, created_at)"
        " SELECT 'tenancy.environment', e.id, %s, 'note', 'Checked after the update.',"
        " %s::timestamptz - make_interval(secs => %s * k) FROM tenancy_environment e,"
        " generate_series(1, %s) k",
        admins[0], now, days * 86400 / (NOTES + 1), NOTES,
    )  # fmt: skip
    sql(
        "INSERT INTO mail_notification (message_id, person_id, channel, read_at)"
        " SELECT m.id, p, 'bell', m.created_at + interval '30 minutes' FROM mail_message m,"
        " unnest(%s::bigint[]) p WHERE m.created_at BETWEEN %s AND %s",
        admins, now - timedelta(days=told_days), now - timedelta(minutes=30),
    )  # fmt: skip


def make_the_rest(people: list[Any], projects: list[Any], days: int) -> None:
    """A row for each person, client or server in the small tables, so that no table is empty.
    Nothing here can send: the mail server and the alert address are `.invalid`, and off."""
    from allauth.account.models import EmailConfirmation
    from allauth.usersessions.models import UserSession
    from django.contrib.sessions.models import Session

    from base.accounts import models as accounts
    from base.audit.models import ServerError
    from base.backup_storage.models import Destination, RecoveryKey
    from base.mail_server.models import MailServer
    from base.tenancy.models import Environment, Team
    from base.tracking import track
    from base.vault import services as vault
    from deploy.models import Deployment
    from discovery.models import DriftProposal, Resource
    from fleet.agents.models import Agent, AgentTask
    from mail.models import PersonSettings
    from monitoring import models as monitoring
    from server_config.models import EnvironmentSetup, LastNumber, SignedOrder
    from source.models import (
        Branch,
        Commit,
        CommitModule,
        CommitProblem,
        EnvironmentBranch,
        Repository,
    )

    now, admin = timezone.now(), people[0]
    soon, client = now + timedelta(days=1), projects[0].client
    environments = list(Environment.objects.order_by("pk"))

    def hashed() -> str:
        return secrets.token_hex(32)

    service = accounts.User.objects.create(
        username="load-service", is_service_account=True, service_account_owner=admin
    )
    track(service, admin)
    accounts.ApiToken.objects.create(
        service_account=service, created_by=admin, prefix="loadtest", token_hash=hashed(),
        expires_at=soon,
    )  # fmt: skip
    for user in people:
        session, agent_name = secrets.token_hex(16), "Load test"
        Session.objects.create(session_key=session, session_data="", expire_date=soon)
        UserSession.objects.create(
            user=user, session_key=session, ip="192.0.2.1", user_agent=agent_name
        )
        accounts.AccountToken.objects.create(
            user=user, token_hash=hashed(), used_at=now, expires_at=soon
        )
        accounts.TrustedBrowser.objects.create(
            user=user, token_hash=hashed(), label=agent_name, last_used_at=now, expires_at=soon
        )
        accounts.IdempotencyRecord.objects.create(
            user=user, key=str(uuid.uuid4()), request_hash=hashed(), payload="{}"
        )
        accounts.InterfacePreference.objects.create(user=user)
        accounts.ColumnPreference.objects.create(user=user, view_key="agents.Host:list", columns=[])
        accounts.NavigationEntry.objects.create(
            user=user, kind="client", object_id=client.pk, visited_at=now
        )
        accounts.SavedFilter.objects.create(owner=user, name="Mine", model="agents.Host")
        EmailConfirmation.objects.create(
            email_address=user.emailaddress_set.get(), key=hashed()[:60]
        )
        PersonSettings.objects.create(person=user)
        monitoring.AlertMute.objects.create(user=user, project=projects[-1])
    accounts.PersonCapability.objects.create(user=people[2], capability="add_servers", level="all")
    Team.objects.create(name="Operations")
    for project in projects:
        host, path = "git.load.invalid", f"addons/{project.pk}"
        repository = Repository.objects.create(
            project=project, address=f"https://{host}/{path}", host=host, path=path
        )
        track(repository, admin)
        number = secrets.token_hex(20)
        branch = Branch.objects.create(repository=repository, name="main", commit=number)
        commit = Commit.objects.create(repository=repository, number=number, committed_at=now)
        branch.commits.add(commit)
        CommitModule.objects.bulk_create(
            CommitModule(
                commit=commit, name=f"load_{n}", folder=f"addons/load_{n}", position=n,
                manifest="__manifest__.py", version="19.0.1.0.0", depends=["base", "mail"],
            )
            for n in range(MODULES)
        )  # fmt: skip
        CommitProblem.objects.bulk_create(
            CommitProblem(
                commit=commit, kind="lfs", file=f"addons/load_{n}/static", stops=True,
                text="Load test", what_to_do="Load test",
            )
            for n in range(MODULES // 10)
        )  # fmt: skip
        for environment in project.environments.all():
            EnvironmentBranch.objects.create(environment=environment, branch=branch)
            Deployment.objects.create(
                environment=environment, commit=commit, commit_number=number, requested_by=admin,
                state="failed", failure="Load test", checked_at=now,
            )  # fmt: skip
    for client_id in sorted({project.client_id for project in projects}):
        Destination.objects.create(
            name=f"Load test {client_id}", kind="local", client_id=client_id, folder="/srv/backups"
        )
    RecoveryKey.objects.create(fingerprint=secrets.token_hex(8), position=0)
    MailServer.objects.create(
        name="Load test",
        host="mail.load.invalid",
        port=587,
        from_address="shiso@load.invalid",
        active=False,
    )
    monitoring.Channel.objects.create(
        name="Load test", kind="webhook", url="https://hooks.load.invalid/", active=False
    )
    monitoring.AlertRecipient.objects.create(address="alerts@load.invalid", project=projects[-1])
    vault.store(admin, "load.test", hashed(), "Load test")
    for environment in environments:
        LastNumber.objects.create(environment=environment, number=1)
        monitoring.MaintenanceWindow.objects.create(
            environment=environment, starts_at=now - timedelta(days=1),
            ends_at=now - timedelta(hours=22), reason="Update", created_by=admin,
        )  # fmt: skip
    for database in Resource.objects.filter(kind="database", state="adopted"):
        EnvironmentSetup.objects.create(
            environment=database.environment, environment_kind=database.environment.kind,
            part="backup", database_number=database.pk, database=database.name,
            host=database.host, unit="odoo.service", set_up=True, seen_at=now,
        )  # fmt: skip
    SignedOrder.objects.create(
        task=AgentTask.objects.order_by("pk")[0], text="{}", signature=hashed()
    )
    for agent in Agent.objects.all():
        monitoring.LogRequest.objects.create(
            request_id=secrets.token_hex(8), agent=agent, requested_by=admin, params={},
            claimed_at=now - timedelta(hours=1), expires_at=now - timedelta(minutes=55),
        )  # fmt: skip
    for resource in Resource.objects.filter(state="adopted", kind="runtime"):
        DriftProposal.objects.create(
            resource=resource, state="accepted", resolved_at=now,
            changes={"workers": {"from": 2, "to": 4}},
        )  # fmt: skip
    ServerError.objects.bulk_create(
        ServerError(
            error_id=secrets.token_hex(6), method="GET", path="/api/v1/navigation", status=500,
            version="0", exception_type="TimeoutError", message="", traceback="",
        )
        for _ in range(days)
    )  # fmt: skip
    sql(
        "UPDATE audit_servererror e SET occurred_at"
        " = %s::timestamptz - make_interval(days => n::int)"
        " FROM (SELECT error_id, row_number() OVER () - 1 AS n FROM audit_servererror) r"
        " WHERE r.error_id = e.error_id", now,
    )  # fmt: skip


def make_stores() -> None:
    """Of each environment one store at its client's destination."""
    from backup.stores import store_for
    from base.backup_storage.models import Destination
    from base.tenancy.models import Environment

    places = {place.client_id: place for place in Destination.objects.exclude(client=None)}
    for environment in Environment.objects.filter(client__in=places):
        store_for(environment, places[environment.client_id])


def make_backups(nights: int) -> None:
    """One backup a night of each database, all complete: the newest counts, each older one expired
    when the next was there. Without operations, for which `PERSON_OPERATIONS` stands."""
    from backup.models import Backup
    from discovery.models import Resource

    rows, day = [], timedelta(days=1)
    databases = Resource.objects.filter(kind="database", state="adopted")
    for database in databases.select_related("environment__project", "environment__client"):
        environment = database.environment
        newest = timezone.now() - timedelta(hours=1 + database.pk % 8)
        for night in range(nights + 1):
            started = newest - night * day
            received = started + timedelta(minutes=20)
            unique = base64.b32encode(secrets.token_bytes(5)).decode().lower()
            rows.append(
                Backup(
                    environment=environment, environment_name=environment.name,
                    project_name=environment.project.name, client_name=environment.client.name,
                    database=database, database_name=database.name, odoo_version="18.0",
                    release="/opt/odoo/addons", type="scheduled",
                    state="expired" if night else "captured", complete=True,
                    name=f"{started:%Y%m%dT%H%M%SZ}-{unique}",
                    manifest_sha256=secrets.token_hex(32), files=40_000, bytes=6 * GIB,
                    started_at=started, data_as_of=started.replace(microsecond=0),
                    received_at=received, expires_at=received + day if night else None,
                    step_id="step-1", run=secrets.token_hex(16),
                    cursor=f"s={secrets.token_hex(16)};i={secrets.token_hex(4)}",
                )
            )  # fmt: skip
    Backup.objects.bulk_create(rows, batch_size=1000)
    make_stores()
    Backup.objects.update(created_at=F("started_at"))


def fill(servers: int, days: int | None = None) -> dict[str, Any]:
    """Fill the database for `servers` servers, back to the retention of each table, or `days` days
    if that is less. Returns the agents' keys and the people's passwords. The newest tables come
    last, so that the data ends when this does."""
    from base.accounts.services import system_actor
    from fleet.agents.models import Agent

    def ago(setting: str) -> datetime:
        return timezone.now() - timedelta(days=kept(setting, days))

    operations = kept("fleet.operation_retention_days", days)
    began = timezone.now() - timedelta(days=operations)
    with transaction.atomic(), at(began):
        people, entries = make_people(began)
        projects = make_clients(people, entries)
    with transaction.atomic():
        keys, templates = make_servers(servers, people, projects, began, operations)
        # the default of a message's date is the real clock, whatever `at` says
        sql("UPDATE mail_message SET created_at = %s", began)
        make_incidents(
            people, kept("monitoring.incident_retention_days", days),
            kept("monitoring.delivery_retention_days", days),
            kept("mail.notification_retention_days", days),
        )  # fmt: skip
        make_the_rest(people, projects, kept("base.error_retention_days", days))
        make_backups(kept("base.token_retention_days", days))
    make_samples(ago("monitoring.average_retention_days").date(), averages=True)
    copy_history(
        templates, kept("discovery.rescan_retention_days", days), operations,
        copy_rules(
            ago("fleet.task_output_retention_days"), ago("base.system_audit_retention_days"),
            system_actor().pk,
        ),
    )  # fmt: skip
    make_samples(ago("monitoring.raw_retention_days").date(), averages=False)
    sql(
        "INSERT INTO agents_agentnonce (key, created_at)"
        " SELECT a.id || ':' || md5(a.id::text || n),"
        " now() - make_interval(secs => n * 700.0 / %s)"
        " FROM agents_agent a, generate_series(1, %s) n", NONCES, NONCES,
    )  # fmt: skip
    Agent.objects.update(last_seen=timezone.now())
    return {"agents": keys, "people": entries}


def seed(servers: int, days: int | None = None) -> None:
    from fleet.agents.models import Host

    database = sql("SELECT current_database()")[0][
        0
    ]  # the name first: another has no servers table
    if reason := refusal(database, 0) or refusal(database, Host.objects.count()):
        raise SystemExit(reason)
    started = time.monotonic()
    write_keys(fill(servers, days))
    sql("VACUUM ANALYZE")
    minutes = (time.monotonic() - started) / 60
    print(f"{'table':34}{'rows':>14}{'bytes':>18}")
    found = sizes()
    for table, rows, size in found:
        print(f"{table:34}{rows:14,}{size:18,}")
    print(f"{'total':34}{sum(r for _, r, _ in found):14,}{sum(s for *_, s in found):18,}")
    for table in empty_tables():
        print(f"empty: {table} ({EMPTY.get(table, 'NOT EXPECTED')})")
    print(f"seeded {servers} servers in {minutes:.1f} min; keys and passwords in {KEYS}")


def heartbeat_body(machine_id: str) -> bytes:
    entries = [
        {"task_id": str(uuid.uuid4()), "state": "started", "journal_seq": n + 1}
        for n in range(SAMPLE_ENTRIES)
    ]
    document = {
        "agent_version": "0.1.0", "machine_id": machine_id, "protocol": {"min": 1, "max": 1},
        "clock_skew_ms": 0, "unfinished": entries,
    }  # fmt: skip
    return json.dumps(document, separators=(",", ":")).encode()


class Stats:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.latency: dict[str, list[float]] = {"poll": [], "heartbeat": []}
        self.errors: dict[str, int] = {}

    def add(self, kind: str, seconds: float, status: int | str) -> None:
        with self.lock:
            self.latency[kind].append(seconds)
            if status not in (200, 204):
                label = f"{kind}:{status}"
                self.errors[label] = self.errors.get(label, 0) + 1


def agent_loop(entry: dict, host: str, port: int, stop: float, stats: Stats) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(entry["key"]))
    conn = http.client.HTTPConnection(host, port, timeout=30)
    next_heartbeat = time.time() + random.uniform(0, 60)
    time.sleep(random.uniform(0, 4))
    while time.time() < stop:
        kind, method, target, body = "poll", "GET", "/agent/v1/tasks/next", b""
        if time.time() >= next_heartbeat:
            kind, method, target = "heartbeat", "POST", "/agent/v1/heartbeat"
            body = heartbeat_body(entry["machine_id"])
            next_heartbeat += 60
        began = time.perf_counter()
        try:
            conn.request(
                method, target, body or None, sign(key, entry["agent"], method, target, body)
            )
            response = conn.getresponse()
            response.read()
            status: int | str = response.status
        except Exception as exc:  # a refused or reset connection is an error to count
            status = type(exc).__name__
            conn.close()
            conn = http.client.HTTPConnection(host, port, timeout=30)
        stats.add(kind, time.perf_counter() - began, status)
        if kind == "poll":
            time.sleep(random.uniform(3, 5))


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * p))] * 1000 if ordered else 0.0


def run(url: str, seconds: int, agents: int) -> None:
    parts = urlsplit(url)
    entries = json.loads(KEYS.read_text())["agents"][:agents]
    stats = Stats()
    stop = time.time() + seconds
    threads = [
        threading.Thread(
            target=agent_loop, args=(e, parts.hostname, parts.port or 80, stop, stats), daemon=True
        )
        for e in entries
    ]
    began = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.time() - began
    total = sum(len(v) for v in stats.latency.values())
    print(f"agents {len(entries)}, {elapsed:.0f} s, {total} requests, {total / elapsed:.1f} req/s")
    for kind, values in stats.latency.items():
        if values:
            print(
                f"{kind:10} n={len(values):6} mean={statistics.mean(values) * 1000:7.1f} ms "
                f"p50={percentile(values, 0.5):7.1f} ms p99={percentile(values, 0.99):7.1f} ms"
            )
    print("errors:", stats.errors or "none")
    print("heartbeat body bytes:", len(heartbeat_body("0" * 32)))


def size() -> None:
    """Bytes per stored value: a narrow table (time, server, metric, value) with its primary key,
    filled with 20 values per server per minute, as the owner asked (about 20 per server)."""
    setup_django()
    from django.db import connection

    servers, minutes, values = 50, 60, 20
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE TEMP TABLE sample (at timestamptz NOT NULL, server integer NOT NULL,"
            " metric smallint NOT NULL, value real NOT NULL, PRIMARY KEY (server, at, metric))"
        )
        cursor.execute(
            "INSERT INTO sample SELECT now() - make_interval(mins => m), s, v, random()"
            " FROM generate_series(1, %s) s, generate_series(1, %s) m, generate_series(1, %s) v",
            [servers, minutes, values],
        )
        cursor.execute("SELECT pg_total_relation_size('sample'), count(*) FROM sample")
        total, rows = cursor.fetchone()
    per_row = total / rows
    with connection.cursor() as cursor:  # the same values, one row per server and minute
        cursor.execute(
            "CREATE TEMP TABLE packed (at timestamptz NOT NULL, server integer NOT NULL,"
            " vals real[] NOT NULL, PRIMARY KEY (server, at))"
        )
        cursor.execute(
            "INSERT INTO packed SELECT now() - make_interval(mins => m), s,"
            " (SELECT array_agg(random()::real) FROM generate_series(1, %s))"
            " FROM generate_series(1, %s) s, generate_series(1, %s) m",
            [values, servers, minutes],
        )
        cursor.execute("SELECT pg_total_relation_size('packed'), count(*) FROM packed")
        packed_total, packed_rows = cursor.fetchone()
    packed_day = packed_total / packed_rows * 1440
    per_server_day = per_row * values * 1440
    print(f"{rows} rows, {total} bytes: {per_row:.1f} bytes per value (heap + primary key)")
    print(f"{values} values a minute per server: {per_server_day / 1e6:.2f} MB per server per day")
    print(
        f"packed, one row per server and minute (real[{values}]): "
        f"{packed_total / packed_rows:.0f} bytes a row, "
        f"{packed_day / 1e6:.2f} MB per server per day"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("seed")
    s.add_argument("--agents", type=int, default=500, help="servers, one agent each")
    s.add_argument("--days", type=int, help="shorter history than the retention settings say")
    r = sub.add_parser("run")
    r.add_argument("--url", default="http://127.0.0.1:8099")
    r.add_argument("--seconds", type=int, default=300)
    r.add_argument("--agents", type=int, default=500)
    sub.add_parser("size")
    args = parser.parse_args()
    if args.command == "seed":
        # like scripts/migrate.sh: only the owner of the schema may make a partition of a past day
        os.environ["SHISO_DB_USER"] = "shiso_migrate"
        os.environ["SHISO_DB_PASSWORD"] = os.environ["SHISO_MIGRATE_DB_PASSWORD"]
        setup_django()
        seed(args.agents, args.days)
    elif args.command == "run":
        run(args.url, args.seconds, args.agents)
    else:
        size()


if __name__ == "__main__":
    main()
