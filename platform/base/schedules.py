"""What base schedules (decision 0170): a daily look at the backup storage, the outgoing email
queue every minute, and the prunes of tables the runtime role may fill but must not let grow
without end. Intervals: idempotency keys hourly (they live 24 hours), sessions and server errors
and audit events daily."""

from datetime import timedelta

from base.scheduling import command_job, prune

SCHEDULES = [
    prune(
        "prune_idempotency_keys",  # decision 0133
        timedelta(hours=1),
        run="base.accounts.idempotency.prune",
    ),
    prune("prune_sessions", timedelta(days=1), run="base.accounts.retention.prune_sessions"),
    prune(
        "prune_expired_rows",  # decisions 0138, 0170, 0178
        timedelta(days=1),
        run="base.accounts.retention.prune_expired_rows",
        days="base.token_retention_days",
    ),
    prune(
        "prune_server_errors",  # decision 0132
        timedelta(days=1),
        role="prune",
        run="base.audit.retention.prune_server_errors",
        days="base.error_retention_days",
        needs=(("audit_servererror", "DELETE"),),
    ),
    prune(
        "prune_audit_events",  # decision 0170, 1 year
        timedelta(days=1),
        role="prune",
        run="base.audit.retention.prune_audit_events",
        days="base.audit_retention_days",
        needs=(("audit_auditevent", "DELETE"),),
    ),
    command_job("mail_send_queue", timedelta(seconds=60)),  # queued emails and their retries
    prune(
        "prune_mail_queue",
        timedelta(days=1),
        run="base.mail_server.retention.prune_queue",
        days="base.mail_queue_retention_days",
        noun="emails",
    ),
    command_job("backup_storage_look", timedelta(days=1)),  # decision 0235: still unchangeable?
]
