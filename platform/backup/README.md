# backup

Backups of an Odoo's database and files, made on its own server by a job that the server's administrator allowed. SHISO starts the job, watches it and writes down what came out. Backups have no screen yet; a database's page says until when its Odoo Enterprise is valid, as the last backup found it.

## Django apps

This module is one app, `backup`.

- `actions.py` is the operation `backup.backup.take` on an environment: one step for each database, one after the other.
- The backups of one server run one after another, each with the memory that `Action.job_memory` says (2 GB); its turn is a lease `jobs:<host id>`, taken together with the service. An operation that waits holds neither. The next is the one that was approved to run first among those that wait; one whose service somebody else holds, one that has ended and one that has not asked for half an hour stop nobody.
- `extensions.py` lets a backup follow its operation; `services.py` does the work: a row for each database, its end, and runs of the job that SHISO did not start.
- A database can move to another client at any time. So its service and folders are looked up through the backup's own environment each time, and are left out when that no longer fits.
- `answers.py` looks at every word of the server again. What it does not believe is not stored, and the backup counts as failed.
- `texts.py` has every sentence a person reads about a backup, also for each error word. The agent's own message for a start that failed is stored with the operation, as for every task.
- `enterprise.py` is the row "Odoo Enterprise" on a database's page, and Attention about it: the subscription ends soon or has ended, or Odoo's own weekly check has not run for 21 days (these for production only), or databases have the same Odoo ID. The row "Same Odoo ID as" names the others on the database's page. Only a database with a finished backup that was made at its present environment is known. SHISO never changes the date, the reason or the code of a subscription, and never reads the code. Of the ID it keeps a hash with its own key, so it compares within one SHISO; after a change of `SHISO_SECRET_KEY` two databases compare again once both had a backup.
- `stores.py` gives each environment a store of its own on a destination, one more for each recovery key and, on storage that nobody can delete from, one for each month (`Repository`). The process that sends a backup only makes the row. The job `make_store_passwords` calculates the password from the recovery key and the store's path, every five minutes, and puts it into the vault. It runs in `run_prune_worker`, which therefore needs `SHISO_RECOVERY_KEY`. The path is written once and never calculated again. A password is given only for the store's own environment (`password_of`), and from then on the store counts as holding backups: its recovery key is still needed, and its destination keeps its client and its place.
- A copy that a server calls "stored" is only its word. `looking.py` (the job `look_at_copies`, every 15 minutes) opens the store on S3 storage itself with the restic that SHISO keeps (`restic.py`), and compares the manifest in the snapshot with the backup's. Only a copy that `counts` makes its backup usable. A folder is its own server's to see. The same job lists each such store once a day (`night.py`): a copy that a complete list lacks is `missing`, and a backup without a copy anywhere is `lost`; a list that failed changes no state. Snapshots that no copy names are only counted.
- On locked or shared storage a copy counts only with a lock on every file of its store, because restic never sends a file again (`locks.py`, in the same job). SHISO lists every version in the store and asks once for the lock of each file; the files that the bucket's setting would lock are not taken on trust. A file without a lock that holds, hidden or written over, closes the store and takes "Unchangeable" from the destination; a lock that ends too soon for a copy closes the store too. A store whose copies count is looked at again once a day. A closed store takes nothing new, the next backup begins the next one, and nothing is deleted.
- `operations.py` is the operation `backup.destination.test`: an administrator has the transfer job of an environment test a destination from its server (`agent/internal/jobs/transfer`, section E.12). It takes the server's turn for jobs. Its job is told where an S3 storage is together with the login, so neither is in the plan, and of its answers only fixed words are stored.
- `Backup` keeps the hash of the manifest: whatever is done with the backup later is compared with this number, never with a file on the server. Runs count in the order of their starts (`started_at`): a newer complete backup expires the older ones, as the job deletes them. After a run whose end is not known, or that SHISO did not start, they are "May be deleted". One with a copy that is or may be on its destination, or was and is missing, is never "expired". `prune_expired_rows` removes failed and expired rows.

The job itself is in `agent/internal/jobs/backup`; its tasks are section E.8 of `docs/protocol/agent-v1.md`.

## Depends on

- `base`: environments, access, the audit log.
- `fleet`: operations and the agent's tasks.
- `discovery`: which database belongs to an environment, and which Odoo service uses it.
- `workflows`: runs the operation.

## Settings

| Setting | Default | Own value for |
|---|---|---|
| `backup.enterprise_notice_days` Warn before Odoo Enterprise ends (days) | 30 | a client |

It is in the section `backups`, `GET` and `PATCH /api/v1/settings/backups`; the own value of a client is the field `backup__enterprise_notice_days` of `/api/v1/models/tenancy.client/<id>`. There is no page for it yet.
