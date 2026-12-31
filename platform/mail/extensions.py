"""The chatter on the models of `base` (decision 0163); `base` cannot name `mail`, as in Odoo,
where `mail` inherits `res.users` and `res.partner`. `fleet` and `monitoring` do the same for
theirs. Never track a secret, a hash, a token or a long text (`thread.validate_tracked`), and track
only what the model's API sends (`thread.check_tracked`)."""

from collections.abc import Sequence
from typing import Any

from rest_framework.request import Request

from base.accounts.scoping import authority_of
from base.inheritance import computed
from mail import access
from mail.thread import MailThread


def with_chatter(records: Sequence[Any], request: Request) -> dict[Any, Any]:
    ctx = authority_of(request)
    return {record.pk: access.has_chatter(ctx, record) for record in records}


class ClientThread(MailThread):
    _inherit = "tenancy.Client"
    tracked_fields = ("name", "is_active")

    @computed(schema={"type": "boolean"}, detail_only=True)
    def has_chatter(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Whether this person may open the client's chatter; its form leaves it out if not."""
        return with_chatter(records, request)


class ProjectThread(MailThread):
    _inherit = "tenancy.Project"
    tracked_fields = ("name",)

    @computed(schema={"type": "boolean"})
    def has_chatter(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Whether this person may open the project's chatter; its form leaves it out if not."""
        return with_chatter(records, request)


class EnvironmentThread(MailThread):
    _inherit = "tenancy.Environment"
    tracked_fields = ("name", "kind")


class PersonThread(MailThread):
    _inherit = "accounts.User"
    tracked_fields = ("first_name", "last_name", "email", "username", "is_active")


class ServiceAccountThread(MailThread):
    _inherit = "accounts.ServiceAccount"
    tracked_fields = ("is_active",)
    own_history = True


class RoleThread(MailThread):
    _inherit = "accounts.Role"
    tracked_fields = ("name",)
