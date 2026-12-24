"""The chatter of a repository, and what its operations show. What SHISO finds out by itself (the
state, the keys of the Git host) is no history: the audit log and the operations have it."""

from collections.abc import Sequence
from typing import Any

from rest_framework.request import Request

from base.accounts.scoping import authority_of
from base.inheritance import Extends, computed
from mail.extensions import with_chatter
from mail.thread import MailThread


class RepositoryThread(MailThread):
    _inherit = "source.Repository"
    tracked_fields = ("address", "use", "allow_internal")
    chatter_of = "project"

    @computed(schema={"type": "boolean"})
    def has_chatter(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Whether this person may open the repository's chatter; its form leaves it out if not."""
        return with_chatter(records, request)


class OperationRepository(Extends):
    _inherit = "operations.Operation"

    @computed(schema={"type": "string", "nullable": True}, detail_only=True)
    def repository_status(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """What the Git host said, for whoever sees the repository: one of its states in words."""
        from source.operations import repositories_of

        seen = repositories_of(list(records), authority_of(request))
        return {
            one.pk: (one.result or {}).get("status") if one.pk in seen else None for one in records
        }
