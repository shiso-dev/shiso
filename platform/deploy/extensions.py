"""What deploy adds to the models of the modules it depends on (decision 0163): a deployment follows
its check."""

import uuid
from collections import Counter
from collections.abc import Sequence
from typing import Any

from base.inheritance import Extends


class OperationDeploy(Extends):
    _inherit = "operations.Operation"

    def save(self, *args: Any, **kwargs: Any) -> None:
        from deploy.actions import CHECK
        from deploy.checking import follow

        super().save(*args, **kwargs)
        if self.action_type == CHECK:  # type: ignore[attr-defined]
            follow(self)  # type: ignore[arg-type]

    @classmethod
    def delete_children(cls, ids: Sequence[uuid.UUID]) -> Counter[str]:
        """A deployment lets go of its operation and stays."""
        from deploy.models import Deployment

        Deployment.objects.filter(operation__in=ids).update(operation=None)
        return super().delete_children(ids)  # type: ignore[misc,no-any-return]
