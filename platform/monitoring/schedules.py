"""What monitoring schedules (decision 0170, point 10): the partitions of the sample tables, the
database-size watch, the evaluator of alert rules, the sending of due alerts, the heartbeat, and the
prune of old incidents and deliveries."""

from datetime import timedelta

from base.scheduling import prune

SCHEDULES = [
    prune("monitoring_partitions", timedelta(hours=1), as_owner=True),  # make, roll up, drop
    prune("monitoring_database_size", timedelta(hours=1)),
    prune("monitoring_evaluate", timedelta(seconds=60)),
    prune(
        "monitoring_prune_incidents",
        timedelta(days=1),
        run="monitoring.retention.prune_incidents",
        days="monitoring.incident_retention_days",
        noun="incidents",
    ),
    prune("monitoring_send_due", timedelta(seconds=60)),
    prune("monitoring_heartbeat", timedelta(minutes=5)),
    prune(
        "monitoring_prune_deliveries",
        timedelta(days=1),
        as_owner=True,
        run="monitoring.retention_deliveries.prune_deliveries",
        days="monitoring.delivery_retention_days",
        noun="deliveries",
        needs=(("monitoring_delivery", "DELETE"),),
    ),
]
