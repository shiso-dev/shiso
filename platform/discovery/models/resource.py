from django.db import models

from base.tenancy.models import Environment
from discovery.models.scan import Scan
from fleet.agents.models import Host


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
