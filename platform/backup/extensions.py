"""What backup adds to the models of the modules it depends on (decision 0163): a backup follows its
operation, so nothing in the operations has to know about backups."""

import uuid
from collections import Counter
from collections.abc import Sequence
from typing import Any

from base.inheritance import Extends


class OperationBackup(Extends):
    _inherit = "operations.Operation"

    def save(self, *args: Any, **kwargs: Any) -> None:
        from backup.actions import TAKE
        from backup.services import follow

        new = self._state.adding
        super().save(*args, **kwargs)
        if self.action_type == TAKE and not new:  # type: ignore[attr-defined]
            follow(self)  # type: ignore[arg-type]

    @classmethod
    def delete_children(cls, ids: Sequence[uuid.UUID]) -> Counter[str]:
        """A backup lets go of its operation and stays."""
        from backup.models import Backup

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


class AgentTaskResultBackup(Extends):
    _inherit = "agents.AgentTaskResult"

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)
        if self.task.type.startswith("core.backup."):  # type: ignore[attr-defined]
            from backup.services import hear

            hear(self)  # type: ignore[arg-type]
