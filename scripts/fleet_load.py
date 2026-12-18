"""Fleet load simulation (AR65, decision 0170, packet M06-0): N agents poll every 3 to 5 s and
send a heartbeat with a 60 s sample batch. A measurement, not a gate: no CI job runs it.

Run inside the dev container, from `platform/`, against a database of your own and a dev server:

    python ../scripts/fleet_load.py seed --agents 500
    python manage.py runserver 127.0.0.1:8099 --noreload      # in another shell
    python ../scripts/fleet_load.py run --url http://127.0.0.1:8099 --seconds 300
    python ../scripts/fleet_load.py size                        # storage per sample batch

`seed` writes the agents' keys to a JSON file. The heartbeat schema (`heartbeat.json`) has no field
for samples yet (M06-1 adds it), so the 60 s batch rides in `unfinished` as 60 entries of about
the size M06-1 will send (200 metric values, about 6 KB). The server stores and validates it like
any heartbeat, so the cost measured is that of a body this size, not of storing samples.
"""

import argparse
import base64
import hashlib
import http.client
import json
import os
import random
import secrets
import statistics
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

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


def seed(count: int) -> None:
    import django

    sys.path.insert(0, str(Path.cwd()))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shiso.settings")
    django.setup()
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import (
        Encoding,
        NoEncryption,
        PrivateFormat,
        PublicFormat,
    )
    from django.utils import timezone

    from base.accounts.models import User
    from fleet.agents.models import Agent, Host

    creator, _ = User.objects.get_or_create(username="load-seed")
    out = []
    for n in range(count):
        key = Ed25519PrivateKey.generate()
        machine = uuid.uuid4().hex
        host = Host.objects.create(
            name=f"load-{n:04d}-{machine[:6]}", created_by=creator, machine_id=machine,
            state="enrolled", enrolled_at=timezone.now(),
        )  # fmt: skip
        agent = Agent.objects.create(
            host=host,
            public_key=b64(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)),
            agent_version="0.1.0", protocol_min=1, protocol_max=1, last_seen=timezone.now(),
        )  # fmt: skip
        raw = key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        out.append({"agent": str(agent.pk), "machine_id": machine, "key": b64(raw)})
    KEYS.write_text(json.dumps(out))
    print(f"seeded {count} agents, keys in {KEYS}")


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
    entries = json.loads(KEYS.read_text())[:agents]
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
    import django

    sys.path.insert(0, str(Path.cwd()))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shiso.settings")
    django.setup()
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
    s.add_argument("--agents", type=int, default=500)
    r = sub.add_parser("run")
    r.add_argument("--url", default="http://127.0.0.1:8099")
    r.add_argument("--seconds", type=int, default=300)
    r.add_argument("--agents", type=int, default=500)
    sub.add_parser("size")
    args = parser.parse_args()
    if args.command == "seed":
        seed(args.agents)
    elif args.command == "run":
        run(args.url, args.seconds, args.agents)
    else:
        size()


if __name__ == "__main__":
    main()
