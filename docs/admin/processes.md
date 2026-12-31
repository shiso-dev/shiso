# The programs of SHISO

For the administrator of the SHISO server. SHISO is several programs that run side by side, all from the same release. To upgrade, stop all of them, the web programs too. Run the migrations (`scripts/migrate.sh`). Then start all of them from the new release.

| Program | What it does | What you see when it does not run |
|---|---|---|
| The web program | Shows the screens and answers the agents | Nobody can open SHISO |
| The program for held requests | Answers the agents that wait for a log request, and the open pages that wait for a notification | Logs of a server do not load. The bell changes only when you open another page or come back to the window |
| The Git service (`python -m source.git_service.starter`, as in `deploy/dev/compose.yaml`) | Runs Git, for the repositories of your projects | "Verify" fails for every repository, and no new commits arrive |
| `manage.py run_dispatcher` | Hands each operation to a worker | Operations stay queued |
| `manage.py run_worker` | Runs what people start, and the timetable: alerts and small clean-ups | Operations stay queued. With Monitoring, no alert opens and no alert message goes out, and SHISO's heartbeat message stops |
| `manage.py run_background_worker` | Runs the automatic scans of your servers, so that they never hold up what people start | See [below](#when-automatic-scans-do-not-run) |
| `manage.py run_prune_worker` | Removes old records, and makes room for new measurements | With Monitoring, the alert "Job not run in time" opens after some hours. The database grows |

SHISO also needs PostgreSQL and a Temporal service. Run each worker command as a service that starts again when it stops. When none of them has run a job well for some hours, administrators see "Scheduled work" under **Attention**.

`run_background_worker` gets the same settings as `run_worker`, and no password that `run_worker` does not have. Only `run_prune_worker` may have `SHISO_PRUNE_DB_PASSWORD` and `SHISO_RECOVERY_KEY`. None of these programs needs `SHISO_MIGRATE_DB_PASSWORD`, the password of the owner of the database.

Give `run_worker` the folder of the attached files too (`SHISO_FILESTORE_DIR`), for reading. It sends the emails, and without the folder an email holds links instead of files.

One person or service account causes at most as many emails about messages and changes in 60 minutes as the setting **Emails one person can cause in an hour, at most** says (500). The others are told in SHISO only, and the audit log says so once an hour. When an administrator changes an account's email address, SHISO sends an email to the address it had; it names no new address and holds no link.

`run_worker` and `run_background_worker` each open up to `SHISO_WORKER_ACTIVITY_SLOTS` database connections and one more. Add up all programs, and keep the sum below `max_connections` of PostgreSQL.

## In containers

`deploy/prod/compose.yaml` runs each program in a container of its own: `web`, `live` (held requests), `dispatcher`, `worker`, `background` and `prune`. Docker starts again what has stopped.

Each worker and the dispatcher take `--check`: it connects to PostgreSQL and Temporal, starts and sends nothing, and ends with 0, or with 1 and one sentence that says what does not answer. The containers run it every minute. After three failures in a row the container shows as unhealthy (`docker compose ps`); nothing ends it, because a restart would not bring PostgreSQL or Temporal back. A program that has ended is started again. The check is a program of its own, so it shows that PostgreSQL and Temporal can be reached, not that the worker itself still takes work.

## When automatic scans do not run

SHISO looks at your servers again and again, as often as the setting **Re-scan adopted servers every (minutes)** says. `run_background_worker` runs these scans. Without it:

- New and changed databases and services do not show. No server is lost, and nothing is deleted.
- What people start works as before, a scan by hand included.
- When no automatic scan has begun for three times that interval, the output of `run_worker` says that automatic scans wait to begin.
- With Monitoring, the alert "Job not run in time" opens a few minutes after that and names `shiso-discovery-rescan`. SHISO's heartbeat message stops too, if you use it.

Start `manage.py run_background_worker`. The scans that waited begin by themselves, and the alert closes a few minutes after the first one. If it is running and the alert stays, check `manage.py run_dispatcher` and the output of both.

## Going back to the version before

The version before looks for the passwords of mail servers and the secrets of alert channels under other names. With all programs stopped and the new release still in place, run these in this order:

```
scripts/migrate.sh monitoring 0012
scripts/migrate.sh mail_server 0002
scripts/migrate.sh vault 0002
```

Then put the old release in its place and start it. Without this it finds no password and no signing secret, and nothing on the screens says so.
