"""What base schedules (decision 0170): the prunes of tables the runtime role may fill but must
not let grow without end. Intervals: idempotency keys hourly (they live 24 hours), sessions and
server errors and audit events daily."""

from datetime import timedelta

from base.scheduling import prune

SCHEDULES = [
    prune("prune_idempotency_keys", timedelta(hours=1)),  # decision 0133
    prune("prune_sessions", timedelta(days=1)),
    prune("prune_expired_rows", timedelta(days=1)),  # decisions 0138, 0170, 0178
    prune("prune_server_errors", timedelta(days=1), as_owner=True),  # decision 0132
    prune("prune_audit_events", timedelta(days=1), as_owner=True),  # decision 0170, 1 year
]
