"""What monitoring schedules (decision 0170, point 10): the partitions of the sample tables, the
database-size watch, the evaluator of alert rules, and the prune of old incidents."""

from datetime import timedelta

from base.scheduling import prune

SCHEDULES = [
    prune("monitoring_partitions", timedelta(hours=1), as_owner=True),  # make, roll up, drop
    prune("monitoring_database_size", timedelta(hours=1)),
    prune("monitoring_evaluate", timedelta(seconds=60)),
    prune("monitoring_prune_incidents", timedelta(days=1)),
]
