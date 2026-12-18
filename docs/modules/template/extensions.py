"""What this add-on adds to the models of the modules it depends on (decision 0163)."""

from collections.abc import Sequence
from typing import Any

from django.db.models import Count
from rest_framework.request import Request

from base.inheritance import Extends, computed
from base.tenancy.models import Client


class ClientMyAddon(Extends):
    _inherit = "tenancy.Client"

    # `groups` takes the access CSV's "who" value: only holders of the permission get the field.
    @computed(schema={"type": "integer"}, groups="see_project_count:all")
    def project_count(cls, records: Sequence[Client], request: Request) -> dict[Any, Any]:
        """The number of projects of each client, in one query for the whole page."""
        counts = dict(
            Client.objects.filter(pk__in=[c.pk for c in records])
            .annotate(n=Count("projects"))
            .values_list("pk", "n")
        )
        return {client.pk: counts.get(client.pk, 0) for client in records}
