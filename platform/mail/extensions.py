"""The chatter on the models of `base` (decision 0163); `base` cannot name `mail`, as in Odoo,
where `mail` inherits `res.users` and `res.partner`. `fleet` and `monitoring` do the same for
theirs. Never track a secret, a hash, a token or a long text (`thread.validate_tracked`)."""

from mail.thread import MailThread


class ClientThread(MailThread):
    _inherit = "tenancy.Client"
    tracked_fields = ("name", "is_active")


class ProjectThread(MailThread):
    _inherit = "tenancy.Project"
    tracked_fields = ("name",)


class EnvironmentThread(MailThread):
    _inherit = "tenancy.Environment"
    tracked_fields = ("name", "kind")


class PersonThread(MailThread):
    _inherit = "accounts.User"
    tracked_fields = ("first_name", "last_name", "email", "username", "is_active")


class RoleThread(MailThread):
    _inherit = "accounts.Role"
    tracked_fields = ("name",)
