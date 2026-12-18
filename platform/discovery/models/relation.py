from django.db import models

from discovery.models.resource import Resource
from discovery.models.scan import Scan


class Relation(models.Model):
    class Kind(models.TextChoices):
        SERVES = "serves"  # runtime -> database
        STORED_IN = "stored_in"  # database -> filestore
        ON_SERVER = "on_server"  # database -> postgres_server
        USES_SERVER = "uses_server"  # runtime -> postgres_server
        ROUTES_TO = "routes_to"  # route -> runtime

    kind = models.CharField(max_length=20, choices=Kind.choices)
    source = models.ForeignKey(Resource, on_delete=models.CASCADE, related_name="relations_out")
    target = models.ForeignKey(Resource, on_delete=models.CASCADE, related_name="relations_in")
    basis = models.CharField(max_length=60)  # how it was derived, e.g. "traefik_labels", "port"
    last_scan = models.ForeignKey(Scan, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "source", "target"], name="relation_uniq")
        ]
