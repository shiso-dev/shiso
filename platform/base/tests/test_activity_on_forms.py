"""Every record form shows Activity unless its XML opts out with `activity="0"` and it is listed
here: a new form that forgets Activity fails this test."""

from base.view_engine.registry import declarations

NO_ACTIVITY = {
    "audit.AuditEvent",
    "configuration.Setting",
    "modules.Module",
    "monitoring.Incident",
    "monitoring.AlertRule",
    "monitoring.Channel",
    "monitoring.AlertRecipient",
    "monitoring.MaintenanceWindow",
    "monitoring.Delivery",
    "mail_server.MailServer",
    "vault.Secret",
    "discovery.Candidate",
    "discovery.Resource",
}


def test_every_form_shows_activity_unless_it_is_listed():
    without = {model for model, found in declarations().items() if not found.form.activity}
    assert without == NO_ACTIVITY, without ^ NO_ACTIVITY
