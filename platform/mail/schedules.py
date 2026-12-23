"""What mail schedules (decision 0170): the prune of read notifications, and of what outlived its
record or its message."""

from datetime import timedelta

from base.scheduling import prune

SCHEDULES = [
    prune(
        "mail_prune_notifications",
        timedelta(days=1),
        run="mail.retention.prune_notifications",
        days="mail.notification_retention_days",
        noun="read notifications",
    ),
    prune(
        "mail_prune_leftovers",  # its process must see the filestore (SHISO_FILESTORE_DIR)
        timedelta(days=1),
        run="mail.retention.prune_leftovers",
    ),
]
