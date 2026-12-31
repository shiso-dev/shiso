"""What backup adds to the models of the modules it depends on (decision 0163): a backup follows its
operation, so nothing in the operations has to know about backups."""

import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from typing import Any

from django.db.models import Model
from rest_framework.request import Request

from base.inheritance import Extends, computed

SUBSCRIPTION = {
    "type": "object",
    "nullable": True,
    "description": "Until when Odoo Enterprise is valid. null: not a database, or Community.",
    "properties": {
        "freshness": {"type": "string", "enum": ["valid", "ends_soon", "ended", "unknown"]},
        "label": {"type": "string"},
        "observed_at": {"type": "string", "format": "date-time", "nullable": True},
        "note": {
            "type": "string",
            "description": "Why the date is not known; when Odoo last checked, while overdue.",
        },
    },
    "required": ["freshness", "label", "observed_at"],
}
SAME_ID = {
    "type": "array",
    "nullable": True,
    "description": "The other databases with the same Odoo ID; without an address if the caller "
    "may not see it. null: none.",
    "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "href": {"type": "string"}},
        "required": ["name"],
    },
}


class ResourceBackup(Extends):
    _inherit = "discovery.Resource"

    status_look = {
        "odoo_enterprise": {
            "valid": ("success", "check", "Valid"),
            "ends_soon": ("warning", "warning", "Ends soon"),
            "ended": ("danger", "cross", "Ended"),
            "unknown": ("neutral", "unknown", "Not known yet"),
        }
    }

    @computed(schema=SUBSCRIPTION, detail_only=True)
    def odoo_enterprise(cls, records: Sequence[Model], request: Request) -> dict[Any, Any]:
        """Until when Odoo Enterprise is valid, as the last backup found it."""
        from backup.enterprise import of_databases

        return of_databases(records, request)  # type: ignore[arg-type]

    @computed(schema=SAME_ID, detail_only=True)
    def same_odoo_id(cls, records: Sequence[Model], request: Request) -> dict[Any, Any]:
        """The other databases that have the Odoo ID of this one."""
        from backup.enterprise import with_the_same_id

        return with_the_same_id(records, request)  # type: ignore[arg-type]


class DestinationBackup(Extends):
    _inherit = "backup_storage.Destination"

    def stays_because(self) -> str:
        """A store's password and path belong to one client and one place."""
        from backup.models import Repository
        from backup.stores import HOLDS_BACKUPS

        held = Repository.objects.filter(destination=self.pk).exists()
        return super().stays_because() or (HOLDS_BACKUPS if held else "")  # type: ignore[misc]


class EnvironmentBackup(Extends):
    _inherit = "tenancy.Environment"

    @classmethod
    def setting_servers(cls) -> dict[str, Callable[[Any], Any]]:
        from backup.send import LIMIT, server_of

        return {**super().setting_servers(), LIMIT: server_of}  # type: ignore[misc]


class OperationBackup(Extends):
    _inherit = "operations.Operation"

    def save(self, *args: Any, **kwargs: Any) -> None:
        from backup import send
        from backup.actions import TAKE
        from backup.services import follow

        new = self._state.adding
        super().save(*args, **kwargs)
        if self.action_type == TAKE and not new:  # type: ignore[attr-defined]
            follow(self)  # type: ignore[arg-type]
        if self.action_type == send.SEND and not new:  # type: ignore[attr-defined]
            send.follow(self)  # type: ignore[arg-type]

    @classmethod
    def delete_children(cls, ids: Sequence[uuid.UUID]) -> Counter[str]:
        """A backup lets go of its operation and stays."""
        from backup.models import Backup, BackupCopy

        BackupCopy.objects.filter(operation__in=ids).update(operation=None)
        Backup.objects.filter(operation__in=ids).update(operation=None)
        return super().delete_children(ids)  # type: ignore[misc,no-any-return]


class AgentTaskBackup(Extends):
    _inherit = "agents.AgentTask"

    def save(self, *args: Any, **kwargs: Any) -> None:
        new = self._state.adding
        super().save(*args, **kwargs)
        if new and self.type == "core.backup.start":  # type: ignore[attr-defined]
            from backup.services import start_given

            start_given(self)  # type: ignore[arg-type]
        if new and self.type == "core.transfer.send":  # type: ignore[attr-defined]
            from backup import send

            send.start_given(self)  # type: ignore[arg-type]


class AgentTaskResultBackup(Extends):
    _inherit = "agents.AgentTaskResult"

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)
        if self.task.type.startswith("core.backup."):  # type: ignore[attr-defined]
            from backup.services import hear

            hear(self)  # type: ignore[arg-type]
