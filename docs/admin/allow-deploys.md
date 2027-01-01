# Let SHISO deploy to an Odoo of your server

For the administrator of the server on which Odoo runs. SHISO can change nothing there before you said yes on the server, and it cannot give that yes itself.

State of this version: the server takes a setup from SHISO, and SHISO can ask it to check again what was set up. The deploy itself comes with a later version. Odoo as a service of systemd is supported, Docker is not yet.

## First, once for each server

```sh
sudo shiso-agent job allow server --approval-key '<the key of your SHISO>'
```

This is your yes for the whole server. The command says what SHISO, and whoever takes it over, can do from then on, and what this server cannot find out by itself. Read it: it holds for every Odoo there, also for one that is added later. Without this yes every order for a deploy, and every setup from SHISO, of backups too, is refused.

| Option | Meaning |
|---|---|
| `--approval-key` | The key whose signature an order must have. Two while SHISO changes from one key to another |
| `--backup-folder` | Where the backups that SHISO sets up will lie, `/var/backups/shiso` without it. |
| `--copies-to` | A folder of this server that backups may be copied to, such as a mounted disk. Give the option once for each folder. It must exist, belong to root and not be writable by its group or open to everybody, and lie outside the backup folder and outside `/home`, `/root`, `/usr` and `/boot`. Its disk needs access lists. Naming folders replaces the list. `--copies-to ''` empties it |
| `--postgres-user` | The user as which PostgreSQL runs here, `postgres` without it |

Where copies may go is agreed here, at the server: SHISO cannot add a folder. Setting up the backups of an environment also sets up the job that sends them to storage, under a user of its own. That user reads the finished backups of its environment and changes nothing there. In each folder of `--copies-to` the setup makes a folder for the environment (`e` and its number), and the job writes there only: the jobs of other environments cannot read it. The job goes with the last backup of the environment.

Run it again to change one of them; what you do not name stays. When a key goes, nothing that it signed counts any more, for no environment. The yes is in `/etc/shiso-agent/server.json`. If that file is damaged, was changed by hand or belongs to somebody else, no order counts.

To take it back:

```sh
sudo shiso-agent job remove server
```

It works also when SHISO cannot be reached or a file of the agent is broken. No order counts from then on, and every job of SHISO's on this server ends: deploys, backups and tests, also one that runs now. Odoo keeps running, and releases and backups stay. If a deploy was cut off, the command first lets its job put back what ran before. If that fails, that one job stays, and the command says what to do. What it could not clean up is listed under `THIS STAYED`.

SHISO goes on watching. Services that you wrote into `helper.toml` yourself stay there too: until you take those lines away, SHISO can still start and stop them.

## Then each environment is set up in SHISO

Nobody types a command for an environment. A person sets it up in SHISO: the server looks, SHISO shows the server's own text, and the person approves exactly this text. The server changes nothing when it differs.

The server reads the user, `odoo.conf`, the databases and the database role from the running service. `ExecStart` must also say with which Python and start script Odoo starts: `/full/path/python3 /full/path/odoo-bin -c ...`, or a start script whose first line names its Python. `python -m odoo` is refused, and so is another program before Python. A database password or `db_host` that stands in `ExecStart` has to stand in `odoo.conf` too. A change of one of these, or of the kind of the environment, needs a new setup.

The wrong service? What Odoo needs for its next start stays with the first one, so a setup refuses to name another. It says which file to take away and which Odoo to restart.

While a deploy runs, or an unfinished one has Odoo closed, nothing is changed. The same holds while a change of the release was cut off, for example by a power cut: the server names the service to start, which puts back what ran before.

The same holds while the record of the last deploy (`run.json`) says that it is not finished: the server names the service to start, which settles it. When that record cannot be read, deploys and set-ups wait until a person has looked at the server. Backups, restore tests and removals that you type on the server do not wait.

That person looks at these, in this order:

1. Is Odoo closed? Then there is a file in `/var/lib/shiso-closed/` that is named after its service.
2. What do `run.json`, `state.json` and `copies.json` in `/var/lib/shiso-deploy/<environment>/` say?
3. Start the job first: `sudo systemctl start shiso-job-deploy-<name>`, and read `sudo journalctl -u shiso-job-deploy-<name> -n 20`. It ends what it can by itself.

Never move `run.json` away while the mark in `/var/lib/shiso-closed/` or a `copies.json` is there, or while `state.json` holds a `change` that is not `null`: the job needs it to open Odoo again and to know what became of the databases. When none of this is so, Odoo runs and no job of SHISO's does (`systemctl list-units 'shiso-job-*'`), a `run.json` that cannot be read may be moved away. Then remove the deploys of this environment and set them up again. The same goes for an `inuse.json` there that cannot be read (`bad_state`); it is written anew at the next check.

After a removal typed on the server, a new setup waits up to 10 minutes. After the clock of the server was wrong, a number that was kept from that time can refuse new orders until the clock has passed it, at most 70 minutes for each such number.

A folder `releases/` of an environment that holds something, without a state of this agent, is left from an earlier SHISO: the setup refuses it. Take its folders out of `addons_path` in `odoo.conf` if they stand there, restart Odoo, then move the folder away and run the command again.

On the server, `sudo shiso-agent job list` shows what is set up, `sudo shiso-agent job last` shows the last text in full, with the lines that you can paste into `psql` as the user that PostgreSQL runs as, `postgres` or that of `--postgres-user` (not into a shell), and `sudo shiso-agent job remove deploy --name e41` takes it back; what Odoo needs for its next start stays and is named.

After an update of the agent, SHISO can show `bad_list`. Then take `/etc/shiso-agent/jobs/deploy-<name>.json` away and set up the environment again. If the agent was not updated since, find out first who changed the file.

## Start and stop, and logs

Two ticks in the setup of an environment, one for starting, stopping and restarting its Odoo service and one for reading its log. Once something is set up, the choice "Change what SHISO may do" changes only them. The log can hold names and email addresses of customers. SHISO writes them into `allow_units` and `allow_log_units` of `/etc/shiso-agent/helper.toml`, only for a service that is an Odoo with a database on this server, does not run as root and belongs to no other environment. Which lines it wrote stands in `/etc/shiso-agent/lines.json`. Taking a tick away, or `sudo shiso-agent job remove server`, removes those lines and leaves the ones you wrote yourself. A service that is ticked can be started and stopped by whoever takes over the program `shiso-agent` on this server, without an order and without a code. The ticks of a service that has left its environment, or was renamed, cannot be taken back from SHISO: only `sudo shiso-agent job remove server` removes those lines.

## When a deploy is refused

A deploy, and its setup, is refused when the code of the environment could reach what belongs to no Odoo, or when nobody can look. That is:

- a database without Odoo's table `ir_module_module` that the role of `odoo.conf` reaches, or that `db_name` names;
- a role that is a superuser, also when it has one database only;
- any other role that the Odoo's system user can become on any PostgreSQL of this server, by `trust`, `peer` or `ident` in `pg_hba.conf`, if it reaches such a database;
- a database that is open to every role and belongs to no Odoo. An empty one is shown instead when its owner also has an Odoo database, or when it is `postgres` or `template1`. Those two are only warned about, with the lines that close them: deployed code could leave objects in them, and what is in `template1` is copied into every new database. Close them; with something in one it is refused;
- a foreign server with a login in a database that is reached;
- rules that cannot be read for sure: a line with a mistake, an included file, a regular expression, another method than a password, `trust`, `peer`, `ident` or `reject`, or a file that changed and was not loaded;
- a PostgreSQL that does not answer or is on another server.

A PostgreSQL that listens on TCP only or on an abstract socket (`@...`) is not found by the search for other roles. One whose socket is listed but cannot be found, for example in a container on the server's network, is shown and refuses nothing, also when the server's own PostgreSQL listens on the same path.

Close it: `sudo shiso-agent job last` has the lines. Or allow it, on the server:

```sh
sudo shiso-agent job allow databases --environment 41
```

Add `--unit odoo-17.service` while the environment was never set up. It shows what is in the way and asks. After your yes, deploys need a person with the code, and one more database in reach, another role or another PostgreSQL is refused again. Where nobody can say who may log in or what is there, your yes covers whatever that allows, now and later. A yes for a superuser covers that whole PostgreSQL, now and later. `sudo shiso-agent job remove databases --environment 41` takes it back. It also ends with `job remove server` and when the server moves to another SHISO. No order of SHISO's can make or change it.

For a database on another server, your yes also takes the addresses that its name has now, and shows them. The job that reads Odoo's facts reaches those addresses only, without a name server. When the database server has another address, run the same command again, type yes, and set the environment up again in SHISO.

## What it writes

| Where | What |
|---|---|
| `/etc/shiso-agent/jobs/deploy-<name>.json` | What you said yes to |
| `/etc/systemd/system/<Odoo service>.d/shiso.conf` | Two lines: Odoo does not start while a deploy has it closed, and it finds the Python packages of a release. A `PYTHONPATH` of your own stays behind them. Odoo is not restarted |
| `/etc/systemd/system/shiso-job-deploy-<name>.service` | The job. It starts with the server, to repair a deploy that a power cut ended, and tries again each minute while it cannot. It runs as root with at most 512 MB of memory, can write only in this environment's own folders, in `/var/lib/shiso-closed` and in the folder of its `odoo.conf`, and reaches no network but this server itself, to ask whether Odoo answers |
| `/etc/systemd/system/shiso-job-facts-e<environment>.service` | The job that says which version and modules this Odoo has. It runs as Odoo's user, with the service's Python, `EnvironmentFile` and `PYTHONPATH`, and of the start command only `--addons-path` and `--data-dir`. It can write nothing but a `/tmp` of its own. With a database behind a socket it has no network. Where `odoo.conf` names the database by `localhost`, `127.0.0.1` or `::1`, it reaches this server only. For a database on another server it reaches that server's addresses only |
| `/etc/systemd/system/shiso-job-facts-pending-e<environment>.service` | The question whether a module waits to be installed, upgraded or removed. It runs as the facts job does and takes no request; only the deploy job starts it |
| `/opt/shiso/envs/<environment>/` | The releases. Only root and the group of the Odoo service can enter this folder, so no other user of the server reads the code |
| `/etc/systemd/system/shiso-job-fetch-e<environment>.service` | The job that fetches code, as a user of its own, `shiso-fetch-<environment>`, which alone can read what it fetched |
| `/etc/systemd/system/shiso-job-place-e<environment>.service` | The job that puts fetched code in place as a release. It runs as root with one right, to read what others own, can write only in `releases/`, and has no network |
| `/etc/systemd/system/shiso-job-try-e<environment>.service` | The job that tries a release before a deploy uses it: for each database it starts a second Odoo on a free port of `127.0.0.1` and asks it for the login page. It runs as Odoo's user, with the service's Python, `EnvironmentFile`, `Environment=`, `Group=`, `UMask=`, `WorkingDirectory=` and groups. It can write Odoo's data folder and a `/tmp` of its own, and has the network of the server. The new release runs there with the live database and may write into it, and into the data folder. Going back to the earlier release does not undo what it wrote. SHISO's helper cannot start it |
| `/etc/systemd/system/shiso-job-try-copy-e<environment>.service` | The database copy of a deploy that updates modules: it copies the databases, puts them back and drops the copies. It runs as Odoo's user and connects to PostgreSQL as Odoo's role. Network and files are as for the facts job; the order it gets is read for it by systemd. Only the deploy job starts it. It does not throw anybody out to make a copy: a connection to a database refuses it |
| `/var/lib/shiso-deploy/<environment>/copies.json`, `update.json` | Which databases have a copy (`shiso-copy-e<environment>-<n>`), and what the database copy is to do; `update.json` is there only while it runs. A copy takes no connections. Putting back exchanges a database with its copy and keeps the changed one (`shiso-old-e<environment>-<n>`). A database that the deploy job saw back is marked in `copies.json`, and only then is the changed one dropped. A database that is there without its copy, the changed one and the mark is taken for a lost copy, and Odoo stays closed. Nothing is dropped of a database that is missing or takes no connections. Before it believes that a copy is made or a database is back, the deploy job asks PostgreSQL's catalogue itself, as PostgreSQL's user. It cannot ask a PostgreSQL on another server: there the word of the database copy counts, which runs as Odoo's user. While an environment keeps copies, another environment whose list has the same database role sees them as databases of that role, and its deploy orders are refused until the copies are dropped |
| `/var/lib/shiso-deploy/<environment>/state.json` | The number of the last order and the release that runs |
| `/var/lib/shiso-deploy/<environment>/inuse.json` | The releases that stay whatever SHISO asks: those that `addons_path` in `odoo.conf` names by their own folder, as it does after Odoo saved its settings, and the one to go back to |
| `/var/lib/shiso-deploy/<environment>/fingerprint.key` | A random key, for root only. The job names the state of `odoo.conf` by a mark made with it, so nobody can try passwords with that mark |
| `/etc/shiso-agent/helper.toml` | The job on the helper's lists, and for the scans the folders of the releases with the `__manifest__.py` of each module. The agent can read no other file of the code |

The group of the Odoo service is the `Group=` of its unit, and without one the group of its user. Whatever else runs in that group can read the code, so two environments whose services have the same group can read each other's code: give each service a group of its own to keep them apart. A service of `--also` that runs as another user needs that group to read the code. After you change the group of a service, set up deploys again: until then a check says that the server changed, and no order counts.

## What a deploy changes in `odoo.conf`

Only `addons_path`, and only when a person approved it. Every other line stays as it is, comments too, and so do the owner and the rights of the file. For that the file needs:

- a line `addons_path` in `[options]` with all folders that Odoo uses now, each with its full path;
- a folder of its own, such as `/etc/odoo`. Directly in `/`, `/etc`, `/opt`, `/srv`, `/home`, `/var`, `/var/lib`, `/mnt`, `/media`, `/tmp` or `/var/tmp` SHISO does not change it. Below `/etc` the folder may hold nothing but such files: no other file, no folder and no link;
- only folders above that one in which nobody but root can write. `/etc/odoo` itself may belong to Odoo's user;
- one service. A second one needs a file of its own;
- no `--addons-path` in the start command and no variable `ODOO_ADDONS_PATH`.

A check says which of these is missing.

The job can write in the whole folder of its `odoo.conf`. When the files of several clients lie together in `/etc/odoo`, the job of each could therefore write in all of them. A folder for each, such as `/etc/odoo/acme`, keeps them apart.

## What is refused

An Odoo that is as good as root. Whoever can deploy code there would have the server. This is about a service that runs as root; is in the group `docker`, `lxd`, `incus-admin`, `disk`, `sudo`, `wheel`, `admin` or `root`; has `sudo` rights without a password; or has added rights (`AmbientCapabilities`) other than for low ports.

A command with full rights (`+`, `!` or `!!` before a command of the service), and a `PYTHONPATH` that SHISO cannot keep (below).

An `odoo.conf` that is a link or lies in a folder of the system.

An `odoo.conf` that Odoo could read in another way than SHISO. Write each option of `[options]` once, as `name = value`, from the start of the line, and nothing below `[DEFAULT]`: Odoo reads those options too. The command names the line.

An Odoo whose start line does not say its settings. `ExecStart` must have `-c /full/path/odoo.conf`, without a variable, and the running Odoo must use that file and the same database options. The database and its role are read from there only: a service with `PGUSER`, `PGHOST`, `PGHOSTADDR`, `PGPORT`, `PGDATABASE` or `PGSERVICE` is refused. Use `db_user`, `db_host`, `db_port` and `db_name` in `odoo.conf`.

An `odoo.conf` that keeps Odoo's log from SHISO, which reads it when it checks a release: a line `syslog` with any value but `False` or an empty one (Odoo 17 and 18 take `0`, `no` and `off` for yes too), a line `log_config` with a file, or a `log_handler` that leaves out the `INFO` lines of `odoo.modules.loading`, such as `odoo:WARNING`. Take the line out, restart Odoo and run the command again. Options in the start command do not matter here.

### An Odoo with a `PYTHONPATH` of its own

Some Odoos find their own program through it. SHISO then puts the packages of a release in front and keeps your value behind them, letter for letter. It never writes in your file. The command shows the value before it asks. When you change it later, a check says so (`python_path`), and nothing is deployed until you ran the command again.

Your value has to be

- one line in the unit, or in a drop-in whose name comes before `shiso.conf` in the alphabet: `Environment=PYTHONPATH=/opt/odoo`, with nothing beside it, and no line `Environment=` without a value;
- full paths of folders, with `:` between them, plain letters and no links;
- folders in which only root and the service's own user can write, and so for every folder above them. SHISO does not look at what lies in them: keep files and folders of other users out;
- what the running Odoo has: restart it after a change.

A value from an `EnvironmentFile`, from the start line or from `PassEnvironment` is refused: it would win over SHISO's, or be lost.

`job remove deploy` takes SHISO's line away if nothing was ever deployed, so what your own files set counts again, also when you set it only after the command. While a release runs, Odoo needs its packages, so the line stays, with the value that you last said yes to. The command says so: until you take the drop-in away, what you set or change in your own files has no effect.

## When a deploy could not be put back

A deploy that was cut off, for example by a power cut, is put back when the job starts next. If something stands in the way, SHISO shows `not_repaired`, and no deploy goes on until it is gone. While Odoo is closed, the job tries again each minute by itself when the way back could not end, when the disk did not give a folder or a file that it needs, and after it crashed. With a record that is damaged or not known, or with no record of why Odoo is closed, it waits for a person. While a deploy is not ended or an Odoo is closed, the agent is not updated: the update waits. The server's journal says what stands in the way:

```
sudo journalctl -u shiso-job-deploy-e41 -n 5
```

| `why` says | What to do |
|---|---|
| Somebody else changed `addons_path` | Look into `/var/lib/shiso-deploy/<environment>/odoo.conf.was`. Write the folders of `before` into `addons_path` of the `odoo.conf` that `path` names, with a comma between them |
| `odoo.conf` is a link, has a second name, or is not there | Put a file of its own there again |
| The folder of `odoo.conf` has the sticky bit | `sudo chmod -t` that folder, for example `sudo chmod -t /etc/odoo`. In such a folder the job cannot replace a file of somebody else |
| Something named `.odoo.conf.shiso-new` cannot be taken away | Take it away. It is what a cut left, or a folder that somebody put in its place |

Then start the service again, and it finishes the repair:

```
sudo systemctl start shiso-job-deploy-e41
```

### Odoo is closed and no record says why

The job found the file that keeps Odoo closed, and no record of an unfinished deploy, for example because `run.json` was moved away or the disk lost it. It does not start Odoo. Look, then open it yourself:

1. `sudo cat /var/lib/shiso-deploy/<environment>/state.json`: `change` has to be `null`, and there has to be no `copies.json` beside that file. If one of the two is not so, leave Odoo closed: a deploy was half way.
2. `ls -l /opt/shiso/envs/<environment>/current` has to lead to the release that `state.json` names as `current` (when that is `null`, there has to be no such link), and `addons_path` in `odoo.conf` has to name the folders that you expect.
3. Remove the file that keeps Odoo closed, and start Odoo:

```
sudo rm /var/lib/shiso-closed/systemd:odoo.service
sudo systemctl start odoo.service
```

### Installing the agent again while Odoo is closed

While Odoo is closed, an update of the agent waits and the deploy job starts again each minute, so the installer cannot go on. To install the agent anew, in the same version or a newer one, run these in this order:

```
sudo systemctl stop shiso-agent-update.path
sudo systemctl stop shiso-agent-update.service shiso-job-deploy-e41.service
```

Then run the install command with `--replace`, and after it:

```
sudo systemctl start shiso-job-deploy-e41
```

The first command stands alone, because `shiso-agent-update.path` would start the updater again at once. The unit, the list and the records of the deploy job stay, and the job that you start at the end repairs. An older version may not be able to read them. If the installer stops before it is done, `sudo systemctl start shiso-agent-update.path` turns the updates on again. A move to another SHISO is refused while a service is kept closed.

## When it says SHARED

The code of this environment can reach another one. Deploys then need a person with the code, in staging and development too. What the command cannot find out counts as shared.

| It says | What to do |
|---|---|
| Another service runs as the same user | Give each Odoo a user of its own. A process counts too, for example one that supervisord or `sudo` starts |
| Another Odoo has the same database role, or nobody can say which one it has | Give each Odoo a role of its own, and start the other one with `-c /full/path/odoo.conf` that names it in `db_user`, without `PGUSER` |
| Another Odoo loads Python code from a folder that belongs to this service's user, or nobody can say from where it loads it | What is deployed here could change that code. Give the other Odoo a copy of its own, or give this folder and those above it to root. Its `PYTHONPATH` has to be a list of full paths |
| The role reaches the database of another Odoo, or has a right on something in it | Take the right away. If that database is a template, every role that may create databases can copy it: `ALTER DATABASE ... IS_TEMPLATE false` |
| A database in `db_name` does not belong to the role | Make the role its owner |
| No `db_name`, and the role has more than one database | Name the databases of this environment in `db_name` |
| A database is open | Every role of this PostgreSQL can create things in it, or has a right on a table. Run the lines that the command prints (below) |

This is about what the code of this environment reaches. Whether another one reaches this one is said there, when the command or a check looks at the other one: for example when its role is a member of this role, may create roles, or was given a right in this database by its name. An Odoo that SHISO never looked at says nothing, so set up each Odoo on a server that has several.

### Databases that are open to every role

Up to version 14, PostgreSQL lets every role (`PUBLIC`) connect to every database and create functions there. A database that was carried over from such a version to a newer one keeps that. Code of one client could then leave a function that the Odoo of another one runs. The command and every check ask each database that this environment can connect to, and its own ones, what `PUBLIC` may do there. Its own databases, `postgres` and `template1` count only while another role can connect to them.

Close each database to the others, as PostgreSQL's administrator: in `psql`, as the user that PostgreSQL runs as (`postgres`, or that of `--postgres-user`), never in a shell. The command prints the lines for what it found. For the database `acme_prod` of the role `acme`:

```sql
\connect "dbname='acme_prod' host='/run/postgresql' port='5432'" \\
\set here false \\
SELECT pg_catalog.current_database() OPERATOR(pg_catalog.=) 'acme_prod' AND pg_catalog.current_setting('port') OPERATOR(pg_catalog.=) '5432' AS here \gset \\
\if :here \\
BEGIN;
REVOKE CONNECT, TEMPORARY ON DATABASE acme_prod FROM PUBLIC; REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT ALL ON SCHEMA public TO acme;
COMMIT;
\else \\
\echo not connected to this database, nothing changed \\
\endif \\
\connect "dbname='postgres' host='/run/postgresql' port='5432'" \\
```

The commands run only when `psql` reached that database on that port. When it prints `not connected to this database, nothing changed`, or says that the connect failed, see why, and paste again. After a failed connect, `psql` can leave out the rest of what you pasted, so paste the blocks that follow again too. Each block ends in the database `postgres`. Its commands count all together or not at all. The `\\` at the end of a line belongs to it.

Lines are printed only when the names of the database, its owner, the schema and the table hold nothing but the letters A to Z, digits, space, `_`, `.` and `-`, do not begin with `-` or a space and do not end with a space, and when the path of the socket folder is as plain. For any other name, take the rights of `PUBLIC` away by hand.

The owner of the database keeps all rights. Look first whether the Odoo of that database logs in as its owner (`\l` shows the owner), because otherwise it cannot connect afterwards. Make its role the owner, or give it rights of its own before you run the lines: `GRANT CONNECT, TEMPORARY ON DATABASE "acme_prod" TO` its name, and `GRANT ALL ON SCHEMA public TO` its name.

A role that only reads there, for example for a report, then needs `GRANT CONNECT ON DATABASE "acme_prod" TO` its name.

Every Odoo connects to the database `postgres`, so it stays open for that, and only the right to create goes. Do the same in `template1`, from which PostgreSQL makes new databases:

```sql
\c postgres
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
\c template1
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
```

By hand, look at the line `You are now connected` after each `\c`: when it fails, `psql` stays in the database that it was in.

If somebody gave `PUBLIC` a right on tables, the command names one of them, with the line that takes it back. `\dp *.*` lists them all: `PUBLIC` is the entry that begins with `=`. For a whole schema:

```sql
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;
```

That also takes away what an extension gave, such as PostGIS on `spatial_ref_sys`. Give it back to the role that needs it.

A database that Odoo makes later is open again on such a version, and the next check says so. What the command does not look at: functions that run with the rights of their owner (`SECURITY DEFINER`), and large objects.

## After somebody took over SHISO

Run `sudo shiso-agent job allow server --approval-key '<the new key>'` once on the server. From then on it refuses everything that was signed with the old key, for every environment.
