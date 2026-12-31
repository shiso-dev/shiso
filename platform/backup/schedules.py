"""What backup schedules: the passwords of its stores, by the process that has the recovery key,
and the sending of finished backups."""

from datetime import timedelta

from base.scheduling import BACKUP, command_job

SCHEDULES = [
    command_job("make_store_passwords", timedelta(minutes=5), role=BACKUP),
    command_job("send_backups", timedelta(minutes=1)),
]
