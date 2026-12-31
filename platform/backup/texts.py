"""What SHISO says about a backup. The server sends words of a fixed list and the sentences are
here, so a backup never shows what a client's server wrote. Its operation does, to whoever reads
the full log: why a start failed, in the agent's words, as for every task."""

COMPLETE = (
    "Complete, not yet test-restored. Every table and every file is in it, as they were at one "
    "moment. Only a test restore on another server shows that it can be loaded."
)
NOT_COMPLETE = "Not complete: something is not in this backup. Everything else is."
FILES = "Some files of Odoo were missing or damaged when the backup was made."
RUNNING = (
    "The backup is running. Until it has ended, do not install or upgrade apps in Odoo and do not "
    "add custom fields: Odoo could wait for the backup, and people for Odoo. When it is complete, "
    "the server deletes the older one at once, and SHISO shows that a little later."
)
WAITING = "The backup has not started yet."
UNHEARD = (
    "SHISO has not heard how this backup ended, and it may still be running. An administrator has "
    "to look at its operation."
)
UNSURE = "A later run on the server may have deleted this backup, so do not rely on it."
EXPIRED = "This backup is no longer kept."
LOST = (
    "No copy of this backup is left: a later run replaced it on its server, "
    "and no storage shows it."
)
ON_ITS_SERVER = "It is on its own server only. If that server is lost, so is this backup."
LEFT_OUT = (
    "Whole tables or sequences are not in this backup. Ask who looks after the database why, "
    "before you rely on it."
)
NOT_CHECKED = (
    "SHISO cannot see two things: a view, function or type that somebody added to a PostgreSQL "
    "extension by hand is not in the backup, and one that was changed during the backup may be in "
    "it in its new form."
)

ALLOW = (
    "The administrator of this server has not allowed SHISO to make this backup yet, or allowed it "
    "for another Odoo service."
)
CLOCK = (
    "The clock of this server is more than a day off, so no backup starts: nobody could tell how "
    "old it is. Set the clock right, wait a minute, and ask again."
)
COMMAND_BELOW = "The command below does it."

LATER = " Try again later."
# Each word a job, its agent or SHISO itself can give for a backup that failed.
ERRORS: dict[str, str] = {
    # SHISO's own
    "job_not_allowed": ALLOW,
    "clock_off": CLOCK,
    "agent_too_old": "The agent on this server is too old to make backups. Update it first.",
    "not_started": (
        "The backup did not start. The agent on the server may be offline, the server may not "
        "allow the backup yet, another operation may have used the Odoo service, or the "
        "environment or somebody's rights changed after the request."
    ),
    "not_run": (
        "This backup was not started, because its operation stopped before it was its turn. The "
        "databases of an environment are backed up one after the other."
    ),
    "other_run_on": (
        "Another run of this backup was still on at the server, so SHISO started none." + LATER
    ),
    "no_end": "SHISO never heard how this backup ended, so it does not count.",
    "answer_not_readable": (
        "The server's answer about this backup cannot be right, so it does not count. Look at the "
        "server, its clock and its agent before you try again."
    ),
    "unknown": "The backup failed for a reason that this version of SHISO does not know.",
    # the job's
    "cancelled": "Somebody cancelled this backup.",
    "storage_full": (
        "The disk with the backup folder has too little free space. A backup needs room for all "
        "files and the database, and 10% stays free."
    ),
    "unsent_backup_waiting": (
        "The disk has no room for a second backup, and SHISO never deletes a complete one to make "
        "room. Give the disk more room, or delete the older backup on the server. Only one that "
        "SHISO was never told about is removed by the next backup."
    ),
    "table_locked": (
        "Another program had locked tables of this database for more than a minute, so the backup "
        "let go before Odoo had to wait." + LATER
    ),
    "table_changed": (
        "In three tries a table was emptied, rewritten or replaced just when the backup began, or "
        "a schema or sequence was replaced while it ran. Keep reporting tools and scripts that do "
        "this away from the time of the backup." + LATER
    ),
    "cleanup_busy": "Odoo's own cleanup of files ran for more than 15 minutes." + LATER,
    "cleanup_not_found": (
        "This Odoo has no scheduled action for its cleanup of files, so SHISO cannot pause it. No "
        "backup is made without that."
    ),
    "time_limit": "The backup took longer than six hours and was stopped.",
    "memory_limit": "The backup needed more memory than its job may use and was stopped.",
    "ended_without_result": (
        "The backup ended without a word, as after a restart of the server. It does not count."
    ),
    "stopped": "The backup was stopped on the server.",
    "pg_dump_version_missing": (
        "The server has no pg_dump of the version of its PostgreSQL. Install the package "
        "postgresql-client of that version."
    ),
    "database_unreachable": "The backup could not log in to the database.",
    "database_error": "PostgreSQL answered with an error during the backup.",
    "wrong_database": "The job reached another database than the one it is for.",
    "not_an_odoo_database": "This database does not look like one of Odoo.",
    "dump_failed": "PostgreSQL could not write out the database.",
    "check_failed": "The backup differed from the database when it was checked, so it was dropped.",
    "restore_failed": "The backup could not be loaded in its check, so it was dropped.",
    "fence_lost": (
        "The connection that pauses Odoo's cleanup of files broke, so the backup was dropped."
    ),
    "files_changed": "Files of Odoo disappeared or changed while they were copied." + LATER,
    "files_unreadable": "The backup could not read all files of Odoo.",
    "no_files_found": "The database names files, but not one of them is in the folder of Odoo.",
    "too_many_files": "Odoo has more files than one backup can hold.",
    "unsupported_storage": "Odoo keeps files in a place that SHISO cannot back up.",
    "folder_changed": "Somebody replaced the backup folder while the backup was written.",
    "folder_unwritable": "The backup could not write to its folder on the server.",
    "already_running": "A backup into the same folder was still running." + LATER,
    "template_outdated": (
        "This server allowed the backup for an older version of the agent. It has to be allowed "
        "again."
    ),
    "bad_arguments": (
        "The job of this backup on the server is damaged. The backup has to be allowed again."
    ),
    "no_invocation_id": "The job of this backup was not started by systemd.",
    "runs_as_root": "The Odoo service runs as root. SHISO makes no backup as root.",
    "internal_error": "The backup job had an error of its own.",
}
MEMORY_LIMIT = (
    "The backup needed more than {:,} MB of memory, which is all that its job may use, and was "
    "stopped."
)
NEEDS_COMMAND = ("job_not_allowed", "template_outdated", "bad_arguments")

# What a copy on a destination says.
COPY_RETRY = "The server does not have restic yet. SHISO tries again by itself."
COPY_WAITING = "Waiting to be sent."
COPY_SENDING = "Being sent. It counts once it was read back and compared."
STORED = "Stored: sent, read back from the storage and compared with the backup."
AS_SAID = "Stored, as its server says. SHISO has not seen it yet."
COPY_MISSING = "The storage no longer shows this backup, so it does not count."
COPY_UNHEARD = (
    "SHISO has not heard how sending ended, so it does not count. An administrator has to look at "
    "its operation."
)
_AGAIN = " Sending can be tried again."
_JOB = "The job that sends backups on this server "
# Each word the transfer job, its agent or SHISO itself can give for a copy that failed.
AGAIN = " SHISO sends it again by itself."
SEND_ERRORS: dict[str, str] = {
    "not_in_storage": (
        "The storage does not hold this backup as it was made, although its server said so."
    ),
    "changed": "The backup on the server is no longer as it was made, so nothing of it counts.",
    "store_gone": "The store on the destination is gone, although backups were sent to it.",
    "wrong_key": "The key does not fit the store on the destination.",
    "store_locked": "The store on the destination was locked by another run." + _AGAIN,
    "upload_failed": "Sending failed, and the storage did not say why." + _AGAIN,
    "read_back": "What the storage gave back is not what was sent, so it does not count." + _AGAIN,
    "cancelled": "Somebody cancelled sending.",
    "storage": "The storage refused." + _AGAIN,
    "not_found": "The storage's name cannot be found from this server." + _AGAIN,
    "address_refused": "The storage's address leads to this server or its network link.",
    "private_address": "The storage has a private address, which its destination does not allow.",
    "unreachable": "The storage cannot be reached from this server." + _AGAIN,
    "redirect": "The storage sends requests elsewhere, which SHISO does not follow.",
    "answer_too_long": "The storage answered with far more than was asked." + _AGAIN,
    "other_content": "The storage gave back another file than the one written." + _AGAIN,
    "not_removed": "The storage did not remove a test file of SHISO.",
    "not_allowed_folder": "This folder is not agreed for copies on this server.",
    "folder_unsafe": (
        "The folder for copies is not safe to use, or the job's setup on this server is from "
        "before the folder was agreed. Allow the backup again."
    ),
    "cannot_write": "The job cannot write in the folder for copies." + _AGAIN,
    "restic_missing": "restic is not installed on this server.",
    "restic_failed": "restic cannot reach the storage from this server." + _AGAIN,
    "bad_request": _JOB + "did not understand the request. Update the agent.",
    "other_environment": _JOB + "belongs to another environment.",
    "no_secrets": _JOB + "was not given what it needs." + _AGAIN,
    "time_limit": "Sending took longer than 12 hours and was stopped." + _AGAIN,
    "memory_limit": "Sending needed more memory than its job may use and was stopped.",
    "ended_without_result": "Sending ended without a word, as after a restart." + _AGAIN,
    "stopped": "Sending was stopped on the server." + _AGAIN,
    "failed": "Sending failed on the server." + _AGAIN,
    # SHISO's own, and the agent's about a start
    "job_not_allowed": _JOB + "is not set up. Allow the backup again.",
    "busy": _JOB + "was doing something else." + _AGAIN,
    "agent_too_old": "The agent on this server is too old to send backups. Update it first.",
    "not_started": "Sending did not start." + _AGAIN,
    "no_end": "SHISO never heard how sending ended, so it does not count." + _AGAIN,
}
# With `storage`: what the storage's own answer meant.
CODES = {
    "full": "The storage is full.",
    "login_refused": "The storage refused the login.",
    "no_bucket": "The storage has no such bucket.",
    "clock": "The storage says the server's clock is wrong.",
}

NOT_READY = "The store on this destination has no password yet. Try again in a few minutes."
ALREADY = "This backup is stored there already."
UNDER_WAY = "A backup is being sent to this destination already."
NOT_SENDABLE = "This environment has no such finished backup."

NO_DATABASE = "This environment has no adopted database, so there is nothing to back up."
NO_SERVICE = "No adopted Odoo service uses the database of this environment."
NOT_SYSTEMD = "Only an Odoo that runs as a service of systemd can be backed up yet."
BAD_NAME = "The database or the Odoo service has a name that cannot be used for a backup."
UNCERTAIN = (
    "SHISO cannot tell for certain that this database belongs to the Odoo service that was found, "
    "so it makes no backup. An administrator has to assign the database to its environment again."
)
SHARED = (
    "The Odoo service of this environment also serves another client. Separate them first: a "
    "backup holds the service, so one client's work would stop the other's."
)
REFUSAL = "Your role does not allow a backup of these environments."

AGENT_UPDATE_NEEDED = (
    'This server needs the agent\'s update for backups to run: set auto_update = "on" in '
    "/etc/shiso-agent/agent.toml, then run sudo systemctl restart shiso-agent."
)
