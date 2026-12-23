# Let SHISO deploy to an Odoo of your server

For the administrator of the server on which Odoo runs. SHISO can change nothing there before you ran this command, and it cannot run or change the command itself.

State of this version: the command prepares a server, and SHISO can ask it to check again what you allowed. The deploy itself comes with a later version. Odoo as a service of systemd is supported, Docker is not yet.

## The command

SHISO shows the line to type. Read it before you run it: it says what SHISO may do from then on.

```sh
sudo shiso-agent job allow deploy --name acme-prod --environment 41 --kind production --unit odoo-17.service \
  --approval-key '<the key that SHISO shows>' \
  --repository git@git.example.com:acme/odoo.git --submodule git@git.example.com:OCA/server-tools.git \
  --host-key "git.example.com ssh-ed25519 AAAA..."
```

| Option | Meaning |
|---|---|
| `--name` | Your name for it, with small letters, digits and hyphens. The unit is `shiso-job-deploy-<name>` |
| `--environment`, `--kind` | SHISO's number of the environment, and `production`, `staging` or `development`. If the kind changes in SHISO, this server refuses its orders until you run the command again |
| `--unit` | The Odoo service |
| `--approval-key` | The key whose signature an order must have. Two while SHISO changes from one key to another |
| `--repository`, `--submodule` | Where the code may come from; `--submodule` once for each |
| `--host-key` | The key of a Git host, as in a `known_hosts` file; once for each. Compare the printed fingerprint with the one the host publishes |
| `--also` | Another service of the same environment that is not an Odoo, such as a web server that reads its files |
| `--accept-rules` | SHISO may deploy without a person when its own rules say so. Never for production, for a staging copy, or for a shared Odoo |

The command reads the user, `odoo.conf`, the databases and the database role from the running service. It prints everything, asks, and changes nothing before the answer `yes`. Run it again after any of these changes: it then prints only what is different.

The wrong service? What Odoo needs for its next start stays with the first one, so the command refuses to name another. It says which file to take away and which Odoo to restart; run it again after that.

While a deploy runs, or an unfinished one has Odoo closed, neither command changes anything.

`sudo shiso-agent job list` shows what is allowed. `sudo shiso-agent job remove deploy --name acme-prod` takes it back; what Odoo needs for its next start stays and is named.

## What it writes

| Where | What |
|---|---|
| `/etc/shiso-agent/jobs/deploy-<name>.json` | What you said yes to |
| `/etc/systemd/system/<Odoo service>.d/shiso.conf` | Two lines: Odoo does not start while a deploy has it closed, and it finds the Python packages of a release. Odoo is not restarted |
| `/etc/systemd/system/shiso-job-deploy-<name>.service` | The job. It starts with the server, to repair a deploy that a power cut ended. It runs as root with at most 512 MB of memory, can write only in this environment's own folders, and uses no network |
| `/opt/shiso/envs/<environment>/` | The releases |
| `/var/lib/shiso-deploy/<environment>/state.json` | The number of the last order and the release that runs |
| `/etc/shiso-agent/helper.toml` | The job on the helper's lists, and for the scans the folders of the releases with the `__manifest__.py` of each module. No other file of the code can be read |

## What is refused

An Odoo that is as good as root. Whoever can deploy code there would have the server. This is about a service that runs as root; is in the group `docker`, `lxd`, `incus-admin`, `disk`, `sudo`, `wheel`, `admin` or `root`; has `sudo` rights without a password; or has added rights (`AmbientCapabilities`) other than for low ports.

A command with full rights (`+`, `!` or `!!` before a command of the service), and a service that sets `PYTHONPATH` itself.

An `odoo.conf` that is a link or lies in a folder of the system.

An `odoo.conf` that Odoo could read in another way than SHISO. Write each option of `[options]` once, as `name = value`, from the start of the line. The command names the line.

An Odoo whose start line does not say its settings. `ExecStart` must have `-c /full/path/odoo.conf`, without a variable, and the running Odoo must use that file and the same database options. The database and its role are read from there only: a service with `PGUSER`, `PGHOST`, `PGHOSTADDR`, `PGPORT`, `PGDATABASE` or `PGSERVICE` is refused. Use `db_user`, `db_host`, `db_port` and `db_name` in `odoo.conf`.

## When it says SHARED

The code of this environment can reach another one. Deploys then need a person with the code, in staging and development too. What the command cannot find out counts as shared.

| It says | What to do |
|---|---|
| Another service runs as the same user | Give each Odoo a user of its own. A process counts too, for example one that supervisord or `sudo` starts |
| Another Odoo has the same database role, or nobody can say which one it has | Give each Odoo a role of its own, and start the other one with `-c /full/path/odoo.conf` that names it in `db_user`, without `PGUSER` |
| The role reaches another database, or has a right on something in it | Take the right away |
| A database in `db_name` does not belong to the role | Make the role its owner |
| No `db_name`, and the role has more than one database | Name the databases of this environment in `db_name` |
| The database is on another server | Nothing: nobody can see from here who else uses it |

Rights that PostgreSQL gives to everybody (`PUBLIC`) are not looked at. Before you allow deploys on a server with databases of several clients, close each database to the others, as PostgreSQL's administrator. For the database `acme_prod` of the role `acme`:

```sql
\c acme_prod
REVOKE CONNECT, TEMPORARY ON DATABASE "acme_prod" FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT ALL ON SCHEMA public TO "acme";
```

The owner of the database keeps all rights. A role that only reads there, for example for a report, then needs `GRANT CONNECT ON DATABASE "acme_prod" TO` its name.

## After somebody took over SHISO

Run the command again with the new approval key in place of the old one. From then on the server refuses everything that was signed with the old key.
