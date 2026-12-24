# Let SHISO deploy to an Odoo of your server

For the administrator of the server on which Odoo runs. SHISO can change nothing there before you ran this command, and it cannot run or change the command itself.

State of this version: the command prepares a server, and SHISO can ask it to check again what you allowed. The deploy itself comes with a later version. Odoo as a service of systemd is supported, Docker is not yet.

## First, once for each server

```sh
sudo shiso-agent job allow server --approval-key '<the key that SHISO shows>'
```

This is your yes for the whole server. The command says what SHISO, and whoever takes it over, can do from then on, and what this server cannot find out by itself. Read it: it holds for every Odoo there, also for one that is added later. Without this yes every order for a deploy is refused. Backups and restore tests that you allowed with their own command need no such yes.

| Option | Meaning |
|---|---|
| `--approval-key` | The key whose signature an order must have. Two while SHISO changes from one key to another |
| `--backup-folder` | Where the backups that SHISO sets up will lie, `/var/backups/shiso` without it. Backups that you allowed with `job allow backup` keep their own folder |
| `--postgres-user` | The user as which PostgreSQL runs here, `postgres` without it |

Run it again to change one of them; what you do not name stays. When a key goes, nothing that it signed counts any more, for no environment. The yes is in `/etc/shiso-agent/server.json`. If that file is damaged, was changed by hand or belongs to somebody else, no order counts.

To take it back:

```sh
sudo shiso-agent job remove server
```

It works also when SHISO cannot be reached or a file of the agent is broken. No order counts from then on, and every job of SHISO's on this server ends: deploys, backups and tests, also one that runs now. Odoo keeps running, and releases and backups stay. If a deploy was cut off, the command first lets its job put back what ran before. If that fails, that one job stays, and the command says what to do. What it could not clean up is listed under `THIS STAYED`.

SHISO goes on watching. Services that you wrote into `helper.toml` yourself stay there too: until you take those lines away, SHISO can still start and stop them.

## The command for one environment

SHISO shows the line to type. Read it before you run it: it says what SHISO may do from then on.

```sh
sudo shiso-agent job allow deploy --name e41 --environment 41 --kind production --unit odoo-17.service \
  --repository git@git.example.com:acme/odoo.git --submodule git@git.example.com:OCA/server-tools.git \
  --host-key "git.example.com ssh-ed25519 AAAA..."
```

| Option | Meaning |
|---|---|
| `--name` | The name SHISO asks for: `e` and SHISO's number of the environment, so `e41` for environment 41. The unit is `shiso-job-deploy-<name>` |
| `--environment`, `--kind` | SHISO's number of the environment, and `production`, `staging` or `development`. If the kind changes in SHISO, this server refuses its orders until you run the command again |
| `--unit` | The Odoo service |
| `--repository`, `--submodule` | Where the code may come from; `--submodule` once for each |
| `--host-key` | The key of a Git host, as in a `known_hosts` file; once for each. Compare the printed fingerprint with the one the host publishes |
| `--also` | Another service of the same environment that is not an Odoo, such as a web server that reads its files |
| `--accept-rules` | SHISO may deploy without a person when its own rules say so. Never for production, for a staging copy, or for a shared Odoo |

The command reads the user, `odoo.conf`, the databases and the database role from the running service. It prints everything, asks, and changes nothing before the answer `yes`. Run it again after any of these changes: it then prints only what is different.

The wrong service? What Odoo needs for its next start stays with the first one, so the command refuses to name another. It says which file to take away and which Odoo to restart; run it again after that.

While a deploy runs, or an unfinished one has Odoo closed, neither command changes anything. The same holds while a change of the release was cut off, for example by a power cut: the command names the service to start, which puts back what ran before. Then run the command again.

`sudo shiso-agent job list` shows what is allowed. `sudo shiso-agent job remove deploy --name e41` takes it back; what Odoo needs for its next start stays and is named.

After an update of the agent, SHISO can show `bad_list`, and a command can say that a list is of an older version. Then take `/etc/shiso-agent/jobs/deploy-<name>.json` away and run `job allow deploy` for that environment again, with the same options. If the agent was not updated since, find out first who changed the file.

## What it writes

| Where | What |
|---|---|
| `/etc/shiso-agent/jobs/deploy-<name>.json` | What you said yes to |
| `/etc/systemd/system/<Odoo service>.d/shiso.conf` | Two lines: Odoo does not start while a deploy has it closed, and it finds the Python packages of a release. A `PYTHONPATH` of your own stays behind them. Odoo is not restarted |
| `/etc/systemd/system/shiso-job-deploy-<name>.service` | The job. It starts with the server, to repair a deploy that a power cut ended. It runs as root with at most 512 MB of memory, can write only in this environment's own folders and in the folder of its `odoo.conf`, and uses no network |
| `/opt/shiso/envs/<environment>/` | The releases |
| `/var/lib/shiso-deploy/<environment>/state.json` | The number of the last order and the release that runs |
| `/var/lib/shiso-deploy/<environment>/fingerprint.key` | A random key, for root only. The job names the state of `odoo.conf` by a mark made with it, so nobody can try passwords with that mark |
| `/etc/shiso-agent/helper.toml` | The job on the helper's lists, and for the scans the folders of the releases with the `__manifest__.py` of each module. No other file of the code can be read |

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

A deploy that was cut off, for example by a power cut, is put back when the job starts next. If something stands in the way, SHISO shows `not_repaired`, and no deploy goes on until it is gone. The server's journal says what it is:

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

## When it says SHARED

The code of this environment can reach another one. Deploys then need a person with the code, in staging and development too. What the command cannot find out counts as shared.

| It says | What to do |
|---|---|
| Another service runs as the same user | Give each Odoo a user of its own. A process counts too, for example one that supervisord or `sudo` starts |
| Another Odoo has the same database role, or nobody can say which one it has | Give each Odoo a role of its own, and start the other one with `-c /full/path/odoo.conf` that names it in `db_user`, without `PGUSER` |
| Another Odoo loads Python code from a folder that belongs to this service's user, or nobody can say from where it loads it | What is deployed here could change that code. Give the other Odoo a copy of its own, or give this folder and those above it to root. Its `PYTHONPATH` has to be a list of full paths |
| The role reaches another database, or has a right on something in it | Take the right away. If that database is a template, every role that may create databases can copy it: `ALTER DATABASE ... IS_TEMPLATE false` |
| A database in `db_name` does not belong to the role | Make the role its owner |
| No `db_name`, and the role has more than one database | Name the databases of this environment in `db_name` |
| A database is open | Every role of this PostgreSQL can create things in it, or has a right on a table. Run the lines that the command prints (below) |
| The database is on another server | Nothing: nobody can see from here who else uses it |

This is about what the code of this environment reaches. Whether another one reaches this one is said there, when the command or a check looks at the other one: for example when its role is a member of this role, may create roles, or was given a right in this database by its name. An Odoo that SHISO never looked at says nothing, so allow the deploys of each Odoo on a server that has several.

### Databases that are open to every role

Up to version 14, PostgreSQL lets every role (`PUBLIC`) connect to every database and create functions there. A database that was carried over from such a version to a newer one keeps that. Code of one client could then leave a function that the Odoo of another one runs. The command and every check ask each database that this environment can connect to, and its own ones, what `PUBLIC` may do there. Its own databases, `postgres` and `template1` count only while another role can connect to them.

Close each database to the others, as PostgreSQL's administrator. The command prints the lines for what it found. For the database `acme_prod` of the role `acme`:

```sql
\c acme_prod
REVOKE CONNECT, TEMPORARY ON DATABASE "acme_prod" FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT ALL ON SCHEMA public TO "acme";
```

The owner of the database keeps all rights. Look first whether the Odoo of that database logs in as its owner (`\l` shows the owner), because otherwise it cannot connect afterwards. Make its role the owner, or give it rights of its own before you run the lines: `GRANT CONNECT, TEMPORARY ON DATABASE "acme_prod" TO` its name, and `GRANT ALL ON SCHEMA public TO` its name.

A role that only reads there, for example for a report, then needs `GRANT CONNECT ON DATABASE "acme_prod" TO` its name.

Every Odoo connects to the database `postgres`, so it stays open for that, and only the right to create goes. Do the same in `template1`, from which PostgreSQL makes new databases:

```sql
\c postgres
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
\c template1
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
```

If somebody gave `PUBLIC` a right on tables, the command names one of them, with the line that takes it back. `\dp *.*` lists them all: `PUBLIC` is the entry that begins with `=`. For a whole schema:

```sql
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;
```

That also takes away what an extension gave, such as PostGIS on `spatial_ref_sys`. Give it back to the role that needs it.

A database that Odoo makes later is open again on such a version, and the next check says so. What the command does not look at: functions that run with the rights of their owner (`SECURITY DEFINER`), and large objects.

## After somebody took over SHISO

Run `sudo shiso-agent job allow server --approval-key '<the new key>'` once on the server. From then on it refuses everything that was signed with the old key, for every environment.
