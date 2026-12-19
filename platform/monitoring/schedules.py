"""What monitoring schedules (decision 0170, point 10): the partitions of the sample tables, and
the database-size watch."""

from datetime import timedelta

from base.scheduling import prune

SCHEDULES = [
    prune("monitoring_partitions", timedelta(hours=1), as_owner=True),  # make, roll up, drop
    prune("monitoring_database_size", timedelta(hours=1)),
]
