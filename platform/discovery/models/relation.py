from django.db import models

from discovery.models.resource import Resource
from discovery.models.scan import Scan


class Relation(models.Model):
    class Kind(models.TextChoices):
        SERVES = "serves"  # runtime -> database
        # runtime -> a database it had, left when an administrator said whose the database is now
        SERVED = "served"
        STORED_IN = "stored_in"  # database -> filestore
        ON_SERVER = "on_server"  # database -> postgres_server
        USES_SERVER = "uses_server"  # runtime -> postgres_server
        ROUTES_TO = "routes_to"  # route -> runtime

    kind = models.CharField(max_length=20, choices=Kind.choices)
    source = models.ForeignKey(Resource, on_delete=models.CASCADE, related_name="relations_out")
    target = models.ForeignKey(Resource, on_delete=models.CASCADE, related_name="relations_in")
    basis = models.CharField(max_length=60)  # how it was derived, e.g. "traefik_labels", "port"
    # Of a service and a database it serves: since when what the service writes is known to be the
    # environment's. Empty: nobody had either of them before.
    since = models.DateTimeField(null=True, blank=True)
    last_scan = models.ForeignKey(Scan, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "source", "target"], name="relation_uniq")
        ]


# a service and every database it has or ever had
HAS_SERVED = (Relation.Kind.SERVES, Relation.Kind.SERVED)
