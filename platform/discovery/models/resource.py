from typing import Any

from django.db import models

from base.tenancy.models import Environment
from base.tracking import Trackable
from discovery.database_server import MORE, Address, address_of, word_of
from discovery.models.place_name import PlaceName
from discovery.models.scan import Scan
from fleet.agents.models import Host


def _is_known(basis: str, flavor: str, address: Address | None) -> bool:
    """Whether a scan knows which PostgreSQL server a service means, by how it found it. A systemd
    service shares the names of its server. A container has its own: "localhost", a socket and an
    empty host are the container itself or say nothing, and a name counts only when one container
    of its networks answers to it (for an older agent: a service of its own Compose project); an
    address is the same place for all of them."""
    if basis in ("container", "gateway"):
        return True
    if flavor == "systemd":
        return basis in ("local", "literal")
    if basis == "literal" and address is not None:
        return not (address.is_loopback or address.is_unspecified or address.is_link_local)
    return basis == "compose_service"


# A service the scans no longer find, whether somebody confirmed that or not.
MISSING = models.Q(state="gone") | models.Q(status__missing=True)
# Also a stopped unit that systemd no longer lists: it may only be stopped, or it was removed.
LOST = MISSING | models.Q(status__unlisted=True)
# The basis of a link to a database that was assigned before a scan found the service on it: the
# service may be another client's, until an administrator assigns the database again.
UNCONFIRMED = "unconfirmed"


def is_stopped(status: dict[str, Any]) -> bool:
    """The unit has no main process (stopped, failed, or waiting to be restarted), or the container
    was created or has exited."""
    if "active_state" in status:
        return status["active_state"] != "active" and not status.get("main_pid")
    return status.get("state") in ("created", "exited", "dead")


class Resource(Trackable, models.Model):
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
            "available": ("neutral", "clock", "Not yet"),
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
    place_name = models.ForeignKey(  # of a database, when another record may be the same one
        PlaceName, null=True, blank=True, on_delete=models.PROTECT, related_name="resources"
    )
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    first_scan = models.ForeignKey(Scan, on_delete=models.PROTECT, related_name="+")
    last_scan = models.ForeignKey(Scan, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "identity"], name="resource_identity_uniq")
        ]

    def runs(self) -> bool | None:
        """Whether this Odoo service ran when last seen; None: nothing seen says."""
        seen = self.status.get("active_state", self.status.get("state"))
        if seen in (None, "unknown"):  # "unknown": an operation could not read it
            return None
        return not is_stopped(self.status)

    def doubt_databases(self) -> None:
        """The service of these names may be another one from now on. The links stay: they also keep
        it from people of other clients."""
        self.relations_out.filter(kind="serves").update(basis=UNCONFIRMED)

    def certain_environments(self) -> set[int | None]:
        """The environments this Odoo service certainly serves, as its last scan saw it. None in
        the answer: nobody can tell, so whatever is done with the service (reading its log,
        stopping it) is for administrators.

        A database is one record for each place and name, so its environment says something only if
        that place is one server for every service ever found on it."""
        environments, doubt = self.judged()
        return {None} if doubt else environments

    def judged(self) -> tuple[set[int | None], str]:
        """The environments of the databases it serves, and why they may be another service's:
        "" (they are not), "moved", "replaced" or "unknown"."""
        if self.status.get("mixed"):  # containers that are not alike share this record
            return {None}, "unknown"
        now = self.relations_out.filter(last_scan_id=self.last_scan_id)
        serves = now.filter(kind="serves")
        found = set(serves.values_list("target__environment_id", "basis"))
        environments: set[int | None] = {environment for environment, _ in found}
        used = now.filter(kind="uses_server").select_related("target").first()
        if not environments or used is None:
            return {None}, "unknown"
        # the scan only follows the names, and another service may have them now
        moved = self.status.get("moved", {})
        if any(self.attributes.get(k) != v for k, v in moved.items()):
            return environments, "moved"
        # assigned before this service was found, or when another one used it: this one may be
        # another client's
        if any(basis == UNCONFIRMED for _, basis in found):
            return environments, "replaced"
        served_by = Resource.objects.filter(
            LOST, relations_out__kind="serves", relations_out__target__in=serves.values("target")
        )
        if served_by.exclude(pk=self.pk).exists():
            return environments, "replaced"
        if used.basis.endswith(MORE):
            return environments, "unknown"
        users = used.target.relations_in.filter(
            kind="uses_server",
            source__relations_out__kind="serves",
            source__relations_out__target__in=serves.values("target"),
        ).values_list("basis", "source__flavor", "source__host_id")
        address = address_of(word_of(used.target.identity))
        one_server = all(
            _is_known(basis.removesuffix(MORE), flavor, address) for basis, flavor, _ in users
        )
        everywhere = address is not None and address.is_global
        if one_server and (everywhere or len({host for _, _, host in users}) == 1):
            return environments, ""
        return environments, "unknown"
