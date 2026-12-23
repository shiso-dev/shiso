"""What fleet adds to the models of the modules it depends on (decision 0163), and the computed
fields of its own `operations.Operation` (decision 0161, point 25)."""

from collections.abc import Sequence
from typing import Any

from rest_framework.request import Request

from base.inheritance import Extends, computed
from base.tenancy.models import Client
from mail import followers
from mail.thread import MailThread


class ClientFleet(Extends):
    _inherit = "tenancy.Client"

    @classmethod
    def attention_count(cls, records: Sequence[Client], request: Request) -> dict[int, int]:
        from fleet.operations.attention_counts import attention_clients

        counts: dict[int, int] = super().attention_count(records, request)  # type: ignore[misc]
        for client in attention_clients(request):
            if client in counts:
                counts[client] += 1
        return counts


class OperationFleet(Extends):
    _inherit = "operations.Operation"

    @computed(schema={"type": "boolean"}, detail_only=True)
    def can_revise(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Whether the state allows a revision; the Revise button is hidden when it does not."""
        from fleet.operations.approvals import REVISABLE

        return {operation.pk: operation.state in REVISABLE for operation in records}

    @computed(schema={"type": "boolean"}, detail_only=True)
    def can_cancel(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Whether the state allows a cancel; the Cancel button is hidden when it does not."""
        from fleet.operations.decisions import CANCELABLE

        return {operation.pk: operation.state in CANCELABLE for operation in records}


class HostThread(MailThread):
    _inherit = "agents.Host"
    tracked_fields = ("name", "location", "provider", "state")

    def track_subtype(self, changed: set[str]) -> str:
        return "agents.host.state" if "state" in changed else super().track_subtype(changed)


class OperationThread(MailThread):
    """People post on an operation; its own steps are the one record of its progress, so it
    writes no automatic rows (decision 0205, amended 22 December 2026). Whoever asks for one
    follows it; one that SHISO makes itself has no follower."""

    _inherit = "operations.Operation"
    automatic = False

    def save(self, *args: Any, **kwargs: Any) -> None:
        adding = self._state.adding
        super().save(*args, **kwargs)
        if adding:
            followers.follow("operations.operation", str(self.pk), self.principal)  # type: ignore[attr-defined]
