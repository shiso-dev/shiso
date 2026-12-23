"""Facts of the stub fixtures F1-F6 as the platform stored them after host-driven scans (C3).

    python scripts/acceptance/c3_check.py DEBIAN_HOST_ID UBUNTU_HOST_ID

Run inside the dev container after scans of both hosts. Prints one PASS/FAIL line per fact. The
same facts are asserted on recorded outputs by
platform/discovery/tests/test_discovery_ingest.py; this one
reads the rows a real agent, worker and dispatcher produced. Stub fixtures only: the real-mode
facts (editions and versions of the owner's images) are not asserted here.
"""

import os
import sys
from pathlib import Path
from typing import Any

import django

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "platform"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shiso.settings")
django.setup()

from discovery.models import Relation, Resource, Scan  # noqa: E402


def main(debian: int, ubuntu: int) -> int:
    failures = 0

    def check(what: str, ok: bool) -> None:
        nonlocal failures
        failures += not ok
        print(("PASS  " if ok else "FAIL  ") + what)

    def get(host: int, kind: str, name: str) -> Resource | None:
        return Resource.objects.filter(host_id=host, kind=kind, name=name).first()

    def attrs(host: int, kind: str, name: str) -> dict[str, Any]:
        row = get(host, kind, name)
        return row.attributes if row else {}

    def related(host: int, kind: str, name: str, relation: str) -> list[str]:
        row = get(host, kind, name)
        found = Relation.objects.filter(source=row, kind=relation) if row else []
        return sorted(r.target.name for r in found)

    d = debian
    a = attrs(d, "runtime", "odoo18.service")
    check(
        "F1 version 18.0 from release.py, edition enterprise from the addons path",
        a.get("version", {}).get("value") == "18.0"
        and a["version"].get("source") == "release_py"
        and a.get("edition", {}).get("value") == "enterprise",
    )
    dups = a.get("duplicates") or [{}]
    check(
        "F1 duplicate module account_accountant, custom path shadowed",
        dups[0].get("module") == "account_accountant"
        and dups[0].get("shadowed") == ["/opt/acme/custom"],
    )
    check("F1 secret keys by name only", a.get("secret_keys") == ["admin_passwd", "db_password"])
    check(
        "F1 serves one database, unverified",
        related(d, "runtime", "odoo18.service", "serves") == ["acme_prod"]
        and attrs(d, "database", "acme_prod").get("label") == "unverified",
    )
    r19 = get(d, "runtime", "odoo19.service")
    names = ["acme_main", "acme_staging", "beta_prod"]
    check(
        "F2 one runtime, three databases, affected scope, sharing unknown before assignment",
        r19 is not None
        and r19.derived.get("databases") == names
        and r19.derived.get("affected_scope") == names
        and r19.derived.get("shared") == "unknown",
    )
    shop = attrs(d, "runtime", "shop/odoo")
    check(
        "F3 version 18, enterprise, from the image name; ODOO_VERSION=19.0 is evidence only",
        shop.get("version", {}).get("value") == "18"
        and shop.get("version", {}).get("source") == "image_name"
        and shop.get("edition", {}).get("value") == "enterprise"
        and shop.get("env_odoo_version", {}).get("use") == "evidence only",
    )
    check(
        "F3 the Traefik route reaches shop/odoo",
        related(d, "route", "shop.example.test", "routes_to") == ["shop/odoo"],
    )
    e19 = attrs(d, "runtime", "erp19/odoo")
    server = get(d, "postgres_server", f"h{d}/erp18/db:5432")
    check(
        "F4 two runtimes share one PostgreSQL server; erp19's edition is unknown",
        server is not None
        and server.derived.get("shared_by") == ["erp18/odoo", "erp19/odoo"]
        and e19.get("edition", {}).get("value") == "unknown",
    )
    link = Relation.objects.filter(
        source__host_id=d, source__name="erp19/odoo", kind="uses_server"
    ).first()
    check(
        "F4 erp19 reaches it through a shared network",
        link is not None and link.basis == "shared_network",
    )
    u = ubuntu
    shop_svc = attrs(u, "runtime", "odoo-shop.service")
    check(
        "F5 unreadable configuration: denied with the pattern, version unknown",
        shop_svc.get("config_status") == "denied"
        and shop_svc.get("missing_permissions") == ["/opt/shop/*.conf"]
        and shop_svc.get("version", {}).get("value") == "unknown",
    )
    route = get(u, "route", "shop.example.test")
    check(
        "F5 nginx route with its certificate subject",
        route is not None
        and route.flavor == "nginx"
        and [c.get("subject") for c in route.status.get("certificates", [])]
        == ["CN=shop.example.test"],
    )
    last = Scan.objects.filter(host_id=u, state="succeeded").order_by("-id").first()
    check(
        "F5/F6 the scan succeeded and is partial; compose unsupported, systemd still answered",
        last is not None
        and last.partial
        and last.probes.get("compose.docker", {}).get("status") == "unsupported"
        and last.probes.get("systemd.units", {}).get("status") == "ok",
    )
    check(
        "no scan adopted anything",
        not Resource.objects.filter(host_id__in=[d, u]).exclude(state="candidate").exists(),
    )
    return failures


if __name__ == "__main__":
    raise SystemExit(1 if main(int(sys.argv[1]), int(sys.argv[2])) else 0)
