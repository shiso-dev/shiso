from ipaddress import IPv4Address, IPv6Address, ip_address

from django.db import models

from base.tenancy.models import Environment
from discovery.models.scan import Scan
from fleet.agents.models import Host


def _address(place: str) -> IPv4Address | IPv6Address | None:
    try:
        address = ip_address(place)
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def _is_known(basis: str, flavor: str, address: IPv4Address | IPv6Address | None) -> bool:
    """Whether a scan knows which PostgreSQL server a service means, by how it found it. A systemd
    service shares the names of its server. A container has its own: "localhost", a socket and an
    empty host are the container itself or say nothing, and a name found anywhere but in its own
    Compose project is a guess; an address is the same place for all of them."""
    if flavor == "systemd":
        return basis in ("local", "literal")
    if basis == "literal" and address is not None:
        return not (address.is_loopback or address.is_unspecified or address.is_link_local)
    return basis == "compose_service"


class Resource(models.Model):
    class Kind(models.TextChoices):
        RUNTIME = "runtime", "Odoo service"
        POSTGRES_SERVER = "postgres_server", "PostgreSQL server"
        DATABASE = "database", "Database"
        FILESTORE = "filestore", "Filestore"
        ROUTE = "route", "Web proxy route"

    class State(models.TextChoices):
        CANDIDATE = "candidate", "Not adopted"
        ADOPTED = "adopted"
        REJECTED = "rejected"
        GONE = "gone"

    status_look = {
        "state": {
            "candidate": ("neutral", "clock"),
            "adopted": ("success", "check"),
            "rejected": ("danger", "cross"),
            "gone": ("neutral", "cross"),
        },
        "state_label": {
            "Not adopted": ("neutral", "clock"),
            "Adopted": ("success", "check"),
            "Rejected": ("danger", "cross"),
            "Gone": ("neutral", "cross"),
        },
        "observation": {  # the words of `discovery.observation.FRESHNESS_LOOK`
            "fresh": ("success", "check", "Up to date"),
            "stale": ("warning", "clock", "Out of date"),
            "offline": ("danger", "cross", "Offline"),
            "unknown": ("neutral", "unknown", "Not checked yet"),
        },
        "isolation_label": {  # the words of `discovery.workspace.ISOLATION_LABELS`
            "Own Odoo service": ("success", "check"),
            "Own PostgreSQL server": ("success", "check"),
            "Needs separation": ("danger", "cross"),
            "Same project and host, not approved": ("warning", "warning"),
            "Not known yet": ("neutral", "unknown"),
        },
        "capabilities": {
            "enabled": ("success", "check", "Enabled"),
            "available": ("info", "clock", "Available"),
            "degraded": ("warning", "warning", "Degraded"),
            "unsupported": ("neutral", "cross", "Unsupported"),
            "unknown": ("neutral", "unknown", "Unknown"),
        },
    }

    kind = models.CharField(max_length=20, choices=Kind.choices)
    flavor = models.CharField(max_length=20, blank=True)  # systemd | compose | nginx | ...
    identity = models.CharField(max_length=500)  # decision 0040; never a container ID
    name = models.CharField(max_length=300)
    host = models.ForeignKey(Host, on_delete=models.PROTECT, related_name="resources")
    state = models.CharField(max_length=10, choices=State.choices, default=State.CANDIDATE)
    attributes = models.JSONField(default=dict)
    status = models.JSONField(default=dict)
    evidence = models.JSONField(default=dict)
    derived = models.JSONField(default=dict)
    # What the operator set at adoption where a scan could not tell (decision 0056): version and
    # edition of a runtime. Never touched by a scan, so a re-scan changes no ownership; the
    # observed value stays in `attributes` as evidence.
    corrections = models.JSONField(default=dict, blank=True)
    # Set by adoption (decision 0056); inventory is visible through it (decision 0049).
    environment = models.ForeignKey(
        Environment, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    first_scan = models.ForeignKey(Scan, on_delete=models.PROTECT, related_name="+")
    last_scan = models.ForeignKey(Scan, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "identity"], name="resource_identity_uniq")
        ]

    def certain_environments(self) -> set[int | None]:
        """The environments this Odoo service certainly serves, as its last scan saw it. None in
        the answer: nobody can tell, so whatever is done with the service (reading its log,
        stopping it) is for administrators.

        A database is one record for each place and name, so its environment says something only if
        that place is one server for every service ever found on it."""
        if self.status.get("mixed"):  # containers that are not alike share this record
            return {None}
        now = self.relations_out.filter(last_scan_id=self.last_scan_id)
        serves = now.filter(kind="serves")
        environments: set[int | None] = set(serves.values_list("target__environment_id", flat=True))
        used = now.filter(kind="uses_server").select_related("target").first()
        if not environments or used is None:
            return {None}
        place = used.target.identity.removeprefix("pg@").rpartition(":")[0]
        users = used.target.relations_in.filter(
            kind="uses_server",
            source__relations_out__kind="serves",
            source__relations_out__target__in=serves.values("target"),
        ).values_list("basis", "source__flavor", "source__host_id")
        address = _address(place)
        one_server = all(_is_known(basis, flavor, address) for basis, flavor, _ in users)
        everywhere = address is not None and address.is_global
        if one_server and (everywhere or len({host for _, _, host in users}) == 1):
            return environments
        return {None}
