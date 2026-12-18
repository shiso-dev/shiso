"""What `base` adds to its own models for higher modules to build on (decision 0163)."""

from collections.abc import Sequence

from rest_framework.request import Request

from base.inheritance import Extends, computed
from base.tenancy.models import Client


class ClientAttention(Extends):
    _inherit = "tenancy.Client"

    @computed(schema={"type": "integer"})
    def attention_count(cls, records: Sequence[Client], request: Request) -> dict[int, int]:
        """How many things need this client's attention; `base` has none, a module that has
        some overrides this, calls `super()` and adds its own."""
        return {client.pk: 0 for client in records}
