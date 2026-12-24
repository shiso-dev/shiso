# backup

Backups of an Odoo's database and files, made on its own server by a job that the server's administrator allowed. SHISO starts the job, watches it and writes down what came out. It has no screen yet.

## Django apps

This module is one app, `backup`.

- `actions.py` is the operation `backup.backup.take` on an environment: one step for each database, one after the other.
- `extensions.py` lets a backup follow its operation; `services.py` does the work: a row for each database, its end, and runs of the job that SHISO did not start.
- A database can move to another client at any time. So its service and folders are looked up through the backup's own environment each time, and are left out when that no longer fits.
- `answers.py` looks at every word of the server again. What it does not believe is not stored, and the backup counts as failed.
- `texts.py` has every sentence a person reads about a backup, also for each error word. The agent's own message for a start that failed is stored with the operation, as for every task.
- `Backup` keeps the hash of the manifest: whatever is done with the backup later is compared with this number, never with a file on the server. Runs count in the order of their starts (`started_at`): a newer complete backup expires the older ones, as the job deletes them. After a run whose end is not known, or that SHISO did not start, they are "May be deleted". `prune_expired_rows` removes failed and expired rows.

The job itself is in `agent/internal/jobs/backup`; its tasks are section E.8 of `docs/protocol/agent-v1.md`.

## Depends on

- `base`: environments, access, the audit log.
- `fleet`: operations and the agent's tasks.
- `discovery`: which database belongs to an environment, and which Odoo service uses it.
- `workflows`: runs the operation.

## Settings

None.
