# Let SHISO back up an Odoo of your server

For the administrator of the server on which Odoo runs, and for who sets it up in SHISO. SHISO can start a backup only after your yes on the server and a setup that somebody read and approved.

State of this version: a backup stays on the server where it was made. If you lose that server, you lose the backup too. Odoo as a service of systemd is supported, Docker is not yet.

## What you need

- The agent of SHISO on this server, and your yes for the whole server: [first, once for each server](allow-deploys.md#first-once-for-each-server).
- Free space for all files of Odoo and its database, once more. During a backup 10% of the disk stays free.
- The package `postgresql-client` of the version of your PostgreSQL.

## Set up the backups of a database

On the page of the environment, press **Set up on server**, or later **Server setup…** in its gear menu. Choose the database and press "Check". The server looks and changes nothing. Read its text, then press **Set up** and approve. The server does exactly what the text says, and nothing when it would differ by then. One setup is for one database. Where the environment has several adopted Odoo services, choose the **Odoo service** first: it offers the databases whose backup it runs. A database that two services serve is offered under one of them. A service that is added later is not set up until somebody does it.

The job runs as the user of this Odoo, never as root, and backs up this one database. The backups go to a folder of its own under `/var/backups/shiso`, or under the folder that you named with `--backup-folder`.

When the user of Odoo cannot log in to PostgreSQL without a password, the text also holds the lines to add there. `sudo shiso-agent job last` shows the last text on the server, with the lines ready to paste.

## Ask for a backup

This version has no button for it, only the API. Send `POST /api/v1/models/operations.operation/` with an `Idempotency-Key` header, a new one for each backup, and the number of the environment:

```json
{"action_type": "backup.backup.take", "action_version": 1, "arguments": {}, "targets": [{"type": "environment", "id": 41}]}
```

`GET /api/v1/models/backup.backup/?environment=41` lists the backups and how each one ended.

The databases of an environment are backed up one after the other. When one fails or is not complete, the ones after it are not started, and the list says so.

## What to know

- Everything that runs as the user of this Odoo, another Odoo too, can read the backups and delete them.
- While a backup runs, Odoo's own cleanup of files waits. Do not install or upgrade apps and do not add custom fields in that time.
- A backup ends after six hours at the latest. It needs at most 2 GB of memory.
- SHISO compares a backup with the checksum that the agent of the same server gave. It finds a backup that changed later, and not a server that lied from the start. Only a test restore on another server shows that a backup works.
- When SHISO cannot know whether a later run deleted a backup, for example because somebody started the job by hand, it says "May be deleted". The next complete backup ends the doubt.
- The clock of the server has to be right: SHISO starts no backup while it is more than a day off.
- The folder keeps the newest complete backup, and the newest one that is not complete. An older one is deleted after a newer one has ended.

## Until when Odoo Enterprise is valid

With each backup SHISO also reads what Odoo wrote into the database about its Enterprise subscription. The page of the database then says "Valid until". For a production database, Attention says it to the people of that client from 30 days before the end, when it has ended, and when Odoo's own weekly check has not run for 21 days; the page then also says when Odoo last checked. The date of a copy for staging stays that of the day of the copy, so a staging database raises none of these.

Attention also says when databases have the same Odoo ID, as after a copy, whatever their environment. The page of each names the others under "Same Odoo ID as". Give the copy an ID of its own.

- SHISO knows this only of a database that it has a finished backup of, and as it was at the last one. Before that the page says "Not known yet", and why. An agent from before this version does not read it: update the agent.
- Odoo writes the date once a week, after it asked `services.odoo.com`. A database that cannot reach that address keeps its old date, also after you renewed.
- SHISO only reads. It never changes the date, the reason or the code of the subscription, and never reads the code. The date, the reason, the time of the check and a hash of the ID leave the server.
- To change the 30 days for everybody, send `PATCH /api/v1/settings/backups` with `{"backup__enterprise_notice_days": "45"}`; for one client, send the same to `/api/v1/models/tenancy.client/<id>`. This version has no page for it.

## The program restic

restic is the program that encrypts a backup and sends it to storage. You install nothing. SHISO downloads it once from GitHub. Your server gets it from SHISO after the command above, and never from anywhere else. It goes again when the last backup of this server is taken away.

The SHISO server needs https to `github.com`, `objects.githubusercontent.com` and `release-assets.githubusercontent.com` for this. While SHISO does not have restic, a backup stays on its server and is sent later, and Attention says why.

On a SHISO without internet, the SHISO administrator carries the file over. Download `restic_0.20.0_linux_amd64.bz2` and `restic_0.20.0_linux_arm64.bz2` from the releases page of restic. Add both: SHISO sends no backup while one is missing. Run on the SHISO server, once for each file:

```sh
uv run python platform/manage.py get_programs --file restic_0.20.0_linux_amd64.bz2
```

A backup that reaches its server before restic does is sent again by itself. If automatic updates of the agent are off (`auto_update = "off"`) and SHISO is newer, the server cannot get restic: Attention then says what to do.

SHISO takes only the file whose checksum it knows. Every process of SHISO needs the same files folder, the one named by `SHISO_FILESTORE_DIR`.

## See it and take it back

A server's messages tell at most one change of its yes each hour, and what was held back when the hour is over; the field **Agent permissions** on its page always says how it is now.

`sudo shiso-agent job list` shows what is set up. `sudo shiso-agent job remove backup --name e41-d7` takes it back on the server; the backups stay in their folder. In SHISO, the same window offers "Take away".
