"""What `base` adds to its own models for higher modules to build on (decision 0163)."""

from collections.abc import Sequence

from rest_framework.request import Request

from base.audit import server_errors
from base.inheritance import Extends, computed
from base.tenancy.models import Client


class ClientAttention(Extends):
    _inherit = "tenancy.Client"

    @computed(schema={"type": "integer"})
    def attention_count(cls, records: Sequence[Client], request: Request) -> dict[int, int]:
        """How many rows of Attention are about this client, of those the caller may see. The rows
        come from the modules: each lists its sources as `ATTENTION` in its `shell.py`."""
        from base import shell_parts  # it reads every module's `shell.py`, so not at start

        counts = {client.pk: 0 for client in records}
        for source in shell_parts.load().attention:
            try:  # one broken module must not stop the list, or the saving, of a client
                clients = list(shell_parts.attention_clients(request, source))
            except Exception as exc:
                server_errors.record(request, exc)
                continue
            for client in clients:
                if client in counts:
                    counts[client] += 1
        return counts
