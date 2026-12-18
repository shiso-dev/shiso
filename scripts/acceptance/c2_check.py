"""Checks of scripts/acceptance/c2_discovery.sh on the outputs the platform stored (dev container):

    python scripts/acceptance/c2_check.py OUTDIR MODE

OUTDIR holds <os>-<type>.json (os debian or ubuntu; type systemd, compose, odoo_files, edge) and
debian-odoo_files-mirrored.json (the same task after the Compose configurations were made readable).
MODE is stub or real. It prints one PASS or FAIL line per check, validates every output against its
schema in docs/protocol/schemas and compares the facts with deploy/dev/fixtures/m03/expected/<MODE>.
"""

import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
OUT, MODE = Path(sys.argv[1]), sys.argv[2]
FAILS = 0


def check(what: str, got: object, want: object) -> None:
    global FAILS
    ok = got == want
    FAILS += not ok
    print(
        f"{'PASS' if ok else 'FAIL'}  {what}" + ("" if ok else f" (got {got!r}, wanted {want!r})")
    )


def load(name: str) -> dict:
    return json.loads((OUT / f"{name}.json").read_text("utf-8"))


def expected(fixture: str) -> dict:
    return json.loads(
        (ROOT / f"deploy/dev/fixtures/m03/expected/{MODE}/{fixture}.json").read_text("utf-8")
    )


def items(doc: dict, key: str) -> list:
    return doc[key]["items"]


def by(entries: list, key: str, value: str) -> dict:
    return next((e for e in entries if e.get(key) == value), {})


# 0. size and schema
schemas = {
    "systemd": "discover-systemd-output.json",
    "compose": "discover-compose-output.json",
    "odoo_files": "discover-odoo-files-output.json",
    "edge": "discover-edge-output.json",
}
for path in sorted(OUT.glob("*.json")):
    task = path.stem.split("-", 1)[1].split("-")[0]
    schema = json.loads((ROOT / "docs/protocol/schemas" / schemas[task]).read_text("utf-8"))
    errors = list(Draft202012Validator(schema).iter_errors(json.loads(path.read_text("utf-8"))))
    check(f"{path.stem}: validates against {schemas[task]}", [e.message[:80] for e in errors], [])
    check(f"{path.stem}: at most 64 KiB", path.stat().st_size <= 64 << 10, True)

# 1. F3 and F4 on debian: version and edition from the image name alone (acceptance 1)
containers = items(load("debian-compose"), "containers")
shop = by([c for c in containers if c["project"] == "shop"], "service", "odoo")
want = expected("F3")["runtime"]
check("F3: image", shop.get("image"), want["image"])
check(
    "F3: Odoo 18 from the image name",
    shop["odoo"]["version"],
    {"value": "18", "source": "image_name"},
)
check(
    "F3: Enterprise from the image name",
    shop["odoo"]["edition"],
    {"value": "enterprise", "source": "image_name"},
)
check("F3: ODOO_VERSION=19.0 is evidence only", shop["evidence"].get("env_odoo_version"), "19.0")
check(
    "F3: the secret variable is present, nothing more",
    shop["env_secret_keys"],
    {"DB_PASSWORD": {"present": True}},
)
erp19 = by([c for c in containers if c["project"] == "erp19"], "service", "odoo")
check(
    "F4: odoo-19-combine is version 19",
    erp19["odoo"]["version"],
    {"value": "19", "source": "image_name"},
)
check("F4: and edition unknown", erp19["odoo"]["edition"], {"value": "unknown", "source": ""})
erp18 = by([c for c in containers if c["project"] == "erp18"], "service", "odoo")
check(
    "F4: the other project is 18 Enterprise",
    (erp18["odoo"]["version"]["value"], erp18["odoo"]["edition"]["value"]),
    ("18", "enterprise"),
)
check(
    "F4: one PostgreSQL image in erp18",
    by([c for c in containers if c["project"] == "erp18"], "service", "db").get("image"),
    "postgres:16",
)

# 2. systemd and odoo_files on debian: F1 and F2
units = items(load("debian-systemd"), "units")
for fx, unit in (("F1", "odoo18.service"), ("F2", "odoo19.service")):
    rt, u = expected(fx)["runtime"], by(units, "unit", unit)
    check(
        f"{fx}: {unit} states",
        (u.get("active_state"), u.get("sub_state"), u.get("user")),
        (rt["active_state"], rt["sub_state"], rt["user"]),
    )
    check(
        f"{fx}: interpreter argv0, not verified",
        (u["process"]["argv0"], u["process"]["interpreter_verified"]),
        (rt["interpreter_argv0"], False),
    )
    check(
        f"{fx}: configuration path from the command line",
        u["process"].get("config_path"),
        rt["config_path"],
    )
check(
    "F2: the command line carries a password option, reported as present",
    by(units, "unit", "odoo19.service")["process"]["secret_options"],
    {"db_password": {"present": True}},
)
files = load("debian-odoo_files")
configs = items(files, "configs")
f1, w1 = by(configs, "path", "/opt/acme/odoo.conf"), expected("F1")
check(
    "F1: version from release.py",
    f1["version"]["value"] + "/" + f1["version"]["source"],
    f"{w1['runtime']['version']}/release_py",
)
check(
    "F1: edition from the add-on paths",
    f1["edition"]["value"] + "/" + f1["edition"]["source"],
    "enterprise/addon_paths",
)
dup = items(f1, "duplicates")
check(
    "F1: the duplicated module and the shadowed path",
    (dup[0]["module"], dup[0]["shadowed"]),
    (w1["duplicate_modules"], [w1["shadowed_path"]]),
)
check("F1: addons_path", ",".join(f1["fields"]["addons_path"]), w1["runtime"]["addons_path"])
check("F1: secret keys", sorted(f1["secret_keys"]), ["admin_passwd", "db_password"])
check(
    "F1: database candidates are unverified",
    [(d["name"], d["verified"]) for d in items(f1, "database_candidates")],
    [("acme_prod", False)],
)
f2, w2 = by(configs, "path", "/opt/acme19/odoo.conf"), expected("F2")
check("F2: version", f2["version"]["value"], w2["runtime"]["version"])
check(
    "F2: the three databases",
    [d["name"] for d in items(f2, "database_candidates")],
    w2["databases"].split(","),
)
check("F2: dbfilter", f2["fields"]["dbfilter"], w2["runtime"]["dbfilter"])

# 3. F3's configuration is a path on the Docker host: denied with its pattern, then readable
shop_cfg = by(configs, "path", "/srv/m03/shop/odoo.conf")
check(
    "F3: the mounted configuration is not readable by the helper: denied",
    shop_cfg.get("status"),
    "denied",
)
check("F3: with the pattern to add", shop_cfg.get("missing"), ["/srv/m03/shop/*.conf"])
check("F3: and the probe says so", files["probes"]["configs"]["status"], "denied")
after = by(items(load("debian-odoo_files-mirrored"), "configs"), "path", "/srv/m03/shop/odoo.conf")
w3 = expected("F3")["runtime"]
check("F3: readable once the host has the file and the pattern", after.get("status"), "ok")
check(
    "F3: configuration fields",
    [after["fields"].get(k) for k in ("db_host", "db_user", "db_name", "http_port")],
    [w3[k] for k in ("db_host", "db_user", "db_name", "http_port")],
)

# 4. F5 and F6 on ubuntu
w5 = expected("F5")
u_files = load("ubuntu-odoo_files")
c5 = by(items(u_files, "configs"), "path", "/opt/shop/odoo.conf")
check("F5: denied", c5.get("status"), "denied")
check("F5: the missing pattern", c5.get("missing"), [w5["missing_permission_pattern"]])
check("F5: version unknown, not guessed", c5["version"]["value"], "unknown")
check(
    "F5: the unit is still listed",
    by(items(load("ubuntu-systemd"), "units"), "unit", "odoo-shop.service").get("active_state"),
    "active",
)
edge = load("ubuntu-edge")
route = by(items(edge, "routes"), "kind", "nginx")
check(
    "F5: Nginx site and upstream",
    (route["server_names"], route["proxy_pass"]),
    ([w5["route"]["server_name"]], [w5["route"]["proxy_pass"]]),
)
cert = items(edge, "certificates")[0]
check(
    "F5: certificate subject and expiry",
    (cert["subject"], cert["not_after"]),
    (w5["route"]["certificate_subject"], w5["route"]["certificate_not_after"]),
)
check("F5: the private key was not requested", "privkey" in json.dumps(edge), False)
u_compose = load("ubuntu-compose")
check(
    "F6: the compose probe is unsupported", u_compose["probes"]["docker"]["status"], "unsupported"
)
check("F6: the Traefik probe needs Docker too", edge["probes"]["traefik"]["status"], "unsupported")
others = {p: s["status"] for p, s in edge["probes"].items() if p != "traefik"}
check("F6: the other edge probes still answered", set(others.values()), {"ok"})
check("F6: systemd answered", load("ubuntu-systemd")["probes"]["units"]["status"], "ok")
sys.exit(1 if FAILS else 0)
