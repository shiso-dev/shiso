"""Upgrade an older SHISO that holds data to the code of this checkout, and check what became of it.

Run it where PostgreSQL is reachable, with the SHISO_DB_* variables and a superuser (PGUSER or
POSTGRES_USER with its password), for example inside the dev container:

    python scripts/check_upgrade.py

It makes three databases of its own, named after SHISO_DB_NAME, and drops them at the end:

1. the older SHISO (`OLD`), installed and filled by its own code with `scripts/fleet_load.py`;
2. a copy of it, upgraded by this checkout with `migrate`;
3. a new installation of this checkout.

Then: every old row and value is still there (2 against 1), the schema equals a new installation
(2 against 3, `compare_schema.py`), the runtime role can use every table, and as that role a person
signs in, a secret opens, every list and record answers and a waiting operation is approved.
A difference that is meant stands, with its reason, in `upgrade_accepted.toml`.
"""

import argparse
import base64
import contextlib
import fcntl
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))
import compare_schema  # noqa: E402  (a script beside this one)

# The older SHISO, until there is a release to upgrade from: the first commit of `development` that
# has the data seed. No migration of it has been changed or removed since, and many came after it.
# Its code runs on this checkout's Python packages.
# shortcut: a commit; take the last release's data once one is published, or at the squash
OLD = "dee2f06e376678986a0972256b5f857a5db7cefe"
SERVERS, DAYS = 3, 2
ACCEPTED = Path(__file__).with_name("upgrade_accepted.toml")
OWNER, RUNTIME = "shiso_migrate", "shiso_app"

Default = Callable[[str, str], Any]


# ---- what became of the data ----


def names(connection: psycopg.Connection, query: str, *params: Any) -> list[str]:
    return [row[0] for row in connection.execute(query, params)]


def tables(connection: psycopg.Connection) -> list[str]:
    """Every table; a partitioned one stands for its partitions."""
    return names(
        connection,
        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace"
        " AND relkind IN ('r', 'p') AND NOT relispartition ORDER BY relname",
    )


def columns(connection: psycopg.Connection, table: str) -> list[str]:
    return names(
        connection,
        "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(%s)"
        " AND attnum > 0 AND NOT attisdropped ORDER BY attnum",
        f'public."{table}"',
    )


def key_of(connection: psycopg.Connection, table: str) -> list[str]:
    return names(
        connection,
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid"
        " AND a.attnum = ANY (i.indkey) WHERE i.indrelid = to_regclass(%s) AND i.indisprimary",
        f'public."{table}"',
    )


def rows(connection: psycopg.Connection, table: str) -> list[dict[str, Any]]:
    query = sql.SQL("SELECT to_jsonb(t) FROM public.{} t").format(sql.Identifier(table))
    return [row for (row,) in connection.execute(query)]


def text(values: list[Any]) -> str:
    return json.dumps(values, sort_keys=True)


def table_differences(
    old: psycopg.Connection, new: psycopg.Connection, table: str, default_of: Default
) -> dict[str, str]:
    """What the upgrade did to one table. Rows are matched by primary key, else whole."""
    had, has = columns(old, table), columns(new, table)
    found = {f"{table}.{column}: column gone": "" for column in had if column not in has}
    kept = [column for column in had if column in has]
    before, after = rows(old, table), rows(new, table)
    key = key_of(old, table)
    if not key or not set(key) <= set(kept):
        was = Counter(text([row[c] for c in kept]) for row in before)
        now = Counter(text([row[c] for c in kept]) for row in after)
        if lost := sum((was - now).values()):
            found[f"{table}: rows lost"] = f"{lost} of {len(before)}"
        if len(after) > len(before):
            found[f"{table}: rows added"] = f"{len(after) - len(before)}"
        return found
    was_by = {text([row[c] for c in key]): row for row in before}
    now_by = {text([row[c] for c in key]): row for row in after}
    if lost := len(was_by.keys() - now_by.keys()):
        found[f"{table}: rows lost"] = f"{lost} of {len(before)}"
    if added := now_by.keys() - was_by.keys():
        found[f"{table}: rows added"] = f"{len(added)}, for example {min(added)}"
    both = was_by.keys() & now_by.keys()
    for column in kept:
        if changed := [k for k in both if was_by[k][column] != now_by[k][column]]:
            example = min(changed)
            found[f"{table}.{column}: values changed"] = (
                f"{len(changed)} rows, for example {example}: "
                f"{was_by[example][column]!r} became {now_by[example][column]!r}"
            )
    computed = names(
        new,
        "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(%s) AND attgenerated <> ''",
        f'public."{table}"',
    )
    for column in (c for c in has if c not in had and c not in computed):
        default = json.loads(json.dumps(default_of(table, column), default=str))
        if wrong := [k for k in both if now_by[k][column] != default]:
            found[f"{table}.{column}: old rows do not have the default of the model"] = (
                f"{len(wrong)} rows, for example {now_by[wrong[0]][column]!r}, not {default!r}"
            )
    return found


def data_differences(
    old: psycopg.Connection, new: psycopg.Connection, default_of: Default
) -> dict[str, str]:
    """One line for each thing that happened to old data, with its detail. New tables and new,
    empty columns are not lines."""
    for connection in (old, new):
        connection.execute("SELECT set_config('TimeZone', 'UTC', true)")
    found: dict[str, str] = {}
    there = set(tables(new))
    for table in tables(old):
        if table not in there:
            found[f"{table}: table gone"] = ""
        else:
            found |= table_differences(old, new, table, default_of)
    return found


def judge(found: set[str], accepted: set[str]) -> tuple[list[str], list[str]]:
    """The lines nobody accepted, and the accepted ones that no longer occur."""
    return sorted(found - accepted), sorted(accepted - found)


# ---- the structure ----


def partitions(connection: psycopg.Connection) -> set[tuple[str, str]]:
    """(partitioned table, first day) of every partition that has a first day."""
    connection.execute("SELECT set_config('TimeZone', 'UTC', true)")
    return set(
        connection.execute(
            "SELECT i.inhparent::regclass::text, substring(pg_get_expr(c.relpartbound, c.oid)"
            " FROM '[0-9]{4}-[0-9]{2}-[0-9]{2}') FROM pg_inherits i"
            " JOIN pg_class c ON c.oid = i.inhrelid AND c.relispartition AND c.relkind = 'r'"
            " WHERE pg_get_expr(c.relpartbound, c.oid) <> 'DEFAULT'"
        ).fetchall()
    )


def same_partitions(first: psycopg.Connection, second: psycopg.Connection) -> None:
    """The seed makes partitions for past days, a new installation only for the coming ones: make
    each database's missing ones with the product's function, so their structure is compared too."""
    here, there = partitions(first), partitions(second)
    for connection, missing in ((first, there - here), (second, here - there)):
        for parent, day in sorted(missing):
            connection.execute("SELECT shiso_prune_create_partition(%s, %s::date)", [parent, day])


def tables_without_rights(connection: psycopg.Connection) -> list[str]:
    """Tables the runtime role cannot read or add to."""
    return names(
        connection,
        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace"
        " AND relkind IN ('r', 'p') AND NOT (has_table_privilege(%s, oid, 'SELECT')"
        " AND has_table_privilege(%s, oid, 'INSERT')) ORDER BY relname",
        RUNTIME,
        RUNTIME,
    )


# ---- in a process with Django: the old seed, and the checks ----


def django_of(root: Path) -> None:
    import django

    sys.path.insert(0, str(root / "platform"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shiso.settings")
    django.setup()


def own_secrets() -> dict[str, Any]:
    """What a mail server and a webhook of the seed keep in the vault, as each is read back."""
    from base.mail_server.models import MailServer
    from monitoring.models import Channel

    mail = MailServer.objects.get(name="Load test")
    hook = Channel.objects.get(name="Load test")
    return {
        "mail password": mail.read_password(),
        "signing secret": hook.secret("signing_secret"),
        "headers": hook.extra_headers(),
    }


def give_them_secrets() -> None:
    """`fleet_load.py` of `OLD` gives them none: without these an upgrade moves no secret."""
    from base.mail_server.models import MailServer
    from monitoring.models import Channel

    MailServer.objects.get(name="Load test").set_password(secrets.token_hex(16))
    hook = Channel.objects.get(name="Load test")
    hook.set_secret("signing_secret", secrets.token_hex(16))
    hook.set_secret("header_value_x-team", secrets.token_hex(16))


def seed(old_root: Path, state: Path) -> None:
    """Run by the old code: fill its database, leave an operation waiting for approval, and note
    what the checks after the upgrade need."""
    spec = importlib.util.spec_from_file_location("fleet_load", old_root / "scripts/fleet_load.py")
    assert spec and spec.loader
    fleet_load = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fleet_load)
    fleet_load.setup_django()

    from base.accounts.models import User
    from base.tenancy.models import Environment
    from base.vault import services as vault
    from fleet.operations import services
    from fleet.operations.actions import ACTIONS

    content = fleet_load.fill(SERVERS, DAYS)
    action = ACTIONS["core.service.restart"]
    environment = Environment.objects.filter(kind="production").order_by("pk")[0]
    operation, _ = services.create_operation(
        User.objects.get(username=content["people"][0]["username"]),
        action_type="core.service.restart", action_version=action.version, arguments={},
        targets=[{"type": "environment", "id": environment.pk}],
        idempotency_key=str(uuid.uuid4()),
    )  # fmt: skip
    assert operation.state == "waiting_for_approval", operation.state
    if unfilled := set(fleet_load.empty_tables()) - set(fleet_load.EMPTY):
        raise SystemExit(f"The seed left these tables empty: {', '.join(sorted(unfilled))}")
    give_them_secrets()
    content |= {"waiting": str(operation.pk), "secret": vault.get("load.test")}
    content |= {"own secrets": own_secrets()}
    with os.fdopen(os.open(state, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(content, file)


def model_default() -> Default:
    from django.apps import apps

    fields = {
        (model._meta.db_table, field.column): field
        for model in apps.get_models(include_auto_created=True)
        for field in model._meta.local_concrete_fields
    }

    def default(table: str, column: str) -> Any:
        if (field := fields.get((table, column))) is None:
            return None
        # get_default() gives an expression, not the value, where the database holds the default
        return field.db_default if field.has_db_default() else field.get_default()

    return default


def database(name: str, user: str) -> psycopg.Connection:
    variable = "SHISO_MIGRATE_DB_PASSWORD" if user == OWNER else "SHISO_DB_PASSWORD"
    return psycopg.connect(
        host=os.environ["SHISO_DB_HOST"], port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=name, user=user, password=os.environ[variable],
    )  # fmt: skip


def audit_rows_are_fixed(upgraded: str) -> str:
    change, delete = "UPDATE audit_auditevent SET action = action", "DELETE FROM audit_auditevent"
    for statement in (change, delete):
        with database(upgraded, RUNTIME) as connection:
            try:
                connection.execute(statement)
            except psycopg.errors.InsufficientPrivilege:
                continue
            connection.rollback()
            return f"The runtime role may run: {statement}"
    return ""


def code_of(secret: str) -> str:
    from allauth.mfa.totp.internal import auth

    counter = next(auth.yield_hotp_counters_from_time())
    return auth.format_hotp_value(auth.hotp_value(secret, counter))


def use(state: dict[str, Any]) -> list[str]:
    """What a person and SHISO do with the old data, through the new code as the runtime role.
    Returns what did not work."""
    from allauth.core import context
    from django.test import Client, RequestFactory

    from base.accounts.models import User
    from base.vault import services as vault
    from base.view_engine.registry import declarations
    from fleet.operations import approvals, services
    from fleet.operations.models import Operation

    failed = []
    signer, approver = state["people"][0], state["people"][1]
    client = Client(HTTP_HOST="localhost")
    login = {"login": signer["username"], "password": signer["password"]}
    answers = [client.post("/accounts/login/", login)]
    answers.append(client.post("/accounts/2fa/authenticate/", {"code": code_of(signer["totp"])}))
    if answers[-1].get("Location", "").endswith("/trust/"):
        answers.append(client.post(answers[-1]["Location"], {}))  # do not trust this browser
    if "_auth_user_id" not in client.session:
        seen = ", ".join(f"{a.status_code} {a.get('Location', '')}".strip() for a in answers)
        return [f"A person cannot sign in with password and two-step code (answers: {seen})."]
    if vault.get("load.test") != state["secret"] or own_secrets() != state["own secrets"]:
        failed.append("A secret of the vault, a mail server or a webhook reads differently.")

    lists = records = 0
    for declaration in declarations().values():
        api = getattr(declaration.view, "api", None)
        if api is None:
            continue
        base = f"/api/v1/models/{api.slug}/"
        listed = client.get(base)
        lists += 1
        if listed.status_code != 200:
            failed.append(f"GET {base}: {listed.status_code}")
            continue
        body = listed.json()
        found = body.get("results", []) if isinstance(body, dict) else body
        if found and not api.list_only:
            record = f"{base}{found[0]['id']}"
            status = client.get(record).status_code
            records += 1
            if status != 200:
                failed.append(f"GET {record}: {status}")
    print(f"asked through the API: {lists} lists, {records} records")

    operation = Operation.objects.get(pk=state["waiting"])
    person = User.objects.get(username=approver["username"])
    number = services.latest_revision(operation).number
    with context.request_context(RequestFactory().post("/")):  # the limit on codes wants one
        approvals.approve_operation(person, operation, number, code_of(approver["totp"]))
    operation.refresh_from_db()
    if operation.state != "queued":
        failed.append(f"The operation that waited for approval is now {operation.state!r}.")
    return failed


def check(old: str, upgraded: str, fresh: str, state: Path, accepted: Path) -> int:
    django_of(ROOT)
    with database(old, OWNER) as before, database(upgraded, OWNER) as after:
        found = data_differences(before, after, model_default())
        print(f"data: {len(tables(before))} tables of the old SHISO compared")
    with database(upgraded, OWNER) as after, database(fresh, OWNER) as new:
        same_partitions(after, new)
        unusable = tables_without_rights(after)
    with database(upgraded, OWNER) as after, database(fresh, OWNER) as new:
        snapshots = [compare_schema.snapshot(new), compare_schema.snapshot(after)]
    schema = compare_schema.differences(*snapshots)
    print(f"schema: {len(snapshots[0])} lines new, {len(snapshots[1])} upgraded")
    found |= {line: "`-` only in a new installation, `+` only upgraded" for line in schema}
    new_lines, stale = judge(set(found), compare_schema.read_accepted(accepted))
    failed = [f"{line} ({found[line]})" if found[line] else line for line in new_lines]
    failed += [f"accepted, but no longer a difference: {line}" for line in stale]
    failed += [f"{table}: the runtime role cannot read it or add to it" for table in unusable]
    if refused := audit_rows_are_fixed(upgraded):
        failed.append(refused)
    print(f"{len(found)} differences, {len(found) - len(new_lines)} accepted")
    # last: it writes to the upgraded database
    try:
        failed += use(json.loads(state.read_text()))
    except Exception as error:
        failed.append(f"Using the upgraded SHISO: {type(error).__name__}: {error}")
    for line in failed:
        print(f"FAILED {line}")
    print("the upgrade keeps the data" if not failed else f"{len(failed)} failed")
    return 1 if failed else 0


# ---- the run: databases and processes ----


def superuser() -> dict[str, str]:
    env = os.environ
    return {
        "PGUSER": env.get("PGUSER") or env["POSTGRES_USER"],
        "PGPASSWORD": env.get("PGPASSWORD") or env["POSTGRES_PASSWORD"],
        "PGHOST": env["SHISO_DB_HOST"],
        "PGPORT": env.get("SHISO_DB_PORT", "5432"),
    }


@contextlib.contextmanager
def server() -> Iterator[psycopg.Connection]:
    login = superuser()
    with psycopg.connect(
        host=login["PGHOST"], port=login["PGPORT"], user=login["PGUSER"],
        password=login["PGPASSWORD"], dbname="postgres", autocommit=True,
    ) as connection:  # fmt: skip
        yield connection


def create(name: str, template: str = "template1") -> None:
    statement = sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
        sql.Identifier(name), sql.Identifier(template)
    )
    with server() as connection:
        connection.execute(statement)
        if template != "template1":  # a copy has no owner of its own yet
            connection.execute(
                sql.SQL("ALTER DATABASE {} OWNER TO {}").format(
                    sql.Identifier(name), sql.Identifier(OWNER)
                )
            )


def drop(name: str) -> None:
    with server() as connection:
        connection.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )


def run(argv: list[str], env: dict[str, str], cwd: Path, quiet: bool = True) -> None:
    done = subprocess.run(argv, env=env, cwd=cwd, capture_output=quiet, text=True)
    if done.returncode:
        raise SystemExit(f"FAILED {' '.join(argv)}\n{done.stdout or ''}{done.stderr or ''}")


def environment(work: Path) -> dict[str, str]:
    """This process's environment, with secrets made for this run. The database roles keep their
    passwords: other databases of the same server use them."""
    env = dict(os.environ)
    for name in ("SHISO_ADDONS_PATH", "SHISO_LOG_FILE", "SHISO_SECRET_KEY_FALLBACKS"):
        env.pop(name, None)

    def key() -> str:
        return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()

    env |= {
        "SHISO_SECRET_KEY": secrets.token_urlsafe(48),
        "SHISO_MFA_ENCRYPTION_KEY": key(),
        "SHISO_VAULT_KEYS": key(),
        "SHISO_IDEMPOTENCY_KEYS": key(),
        "SHISO_ALLOWED_HOSTS": "localhost",
        "SHISO_FILESTORE_DIR": str(work / "filestore"),
    }
    # the role script sets a password for the role that prunes; an install without one gets one here
    env.setdefault("SHISO_PRUNE_DB_PASSWORD", secrets.token_hex(16))
    return env


def as_user(env: dict[str, str], name: str, user: str) -> dict[str, str]:
    variable = "SHISO_MIGRATE_DB_PASSWORD" if user == OWNER else "SHISO_DB_PASSWORD"
    return env | {"SHISO_DB_NAME": name, "SHISO_DB_USER": user, "SHISO_DB_PASSWORD": env[variable]}


def migrate(root: Path, env: dict[str, str], name: str) -> None:
    """The two commands of `scripts/migrate.sh`, with the Python this runs on."""
    for command in (["migrate", "--noinput"], ["createcachetable"]):
        run([sys.executable, "platform/manage.py", *command], as_user(env, name, OWNER), root)


def install(root: Path, env: dict[str, str], name: str) -> None:
    create(name)
    script = root / "deploy" / "dev" / "postgres-init" / "02-shiso-roles.sh"
    # the tests' lock too: two runs of the script altering one role at once would fail
    with open(Path(tempfile.gettempdir()) / "shiso-roles.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        run(["sh", str(script)], env | superuser() | {"SHISO_PLATFORM_DB": name}, root)
    migrate(root, env, name)


def old_code(folder: Path) -> Path:
    """The files of `OLD`, from the Git history of this checkout, or of its main one."""
    repository = next((p / ".git" for p in (ROOT, *ROOT.parents) if (p / ".git").is_dir()), None)
    if repository is None:
        raise SystemExit("No Git history here: name a folder with the old code (--old-code).")
    archive = folder.with_suffix(".tar")
    command = ["git", "-c", "safe.directory=*", f"--git-dir={repository}", "archive"]
    run([*command, f"--output={archive}", OLD], dict(os.environ), ROOT)
    with tarfile.open(archive) as files:
        files.extractall(folder, filter="data")
    return folder


@contextlib.contextmanager
def step(name: str) -> Iterator[None]:
    began = time.monotonic()
    yield
    print(f"-- {name}: {time.monotonic() - began:.0f} s", flush=True)


def whole_run(old_root: Path | None, accepted: Path) -> int:
    stem = f"{os.environ['SHISO_DB_NAME'][:40]}_up_{secrets.token_hex(3)}"
    old, upgraded, fresh = f"{stem}_old", f"{stem}_new", f"{stem}_fresh"
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        env, state = environment(work), work / "state.json"
        this = str(Path(__file__).resolve())
        try:
            with step(f"the old SHISO ({OLD[:12]}) installed"):
                old_root = old_root or old_code(work / "old")
                install(old_root, env, old)
            with step(f"filled by its own code: {SERVERS} servers, {DAYS} days"):
                run([sys.executable, this, "seed", str(old_root), str(state)],
                    as_user(env, old, OWNER), old_root, quiet=False)  # fmt: skip
            with step("upgraded"):
                create(upgraded, template=old)
                migrate(ROOT, env, upgraded)
            with step("a new installation"):
                install(ROOT, env, fresh)
            with step("checked"):
                sys.stdout.flush()
                return subprocess.run(
                    [sys.executable, this, "check", old, upgraded, fresh, str(state),
                     str(accepted)],
                    env=as_user(env, upgraded, RUNTIME), cwd=ROOT,
                ).returncode  # fmt: skip
        finally:
            for name in (old, upgraded, fresh):
                drop(name)


def main() -> int:
    if sys.argv[1:2] == ["seed"]:
        seed(Path(sys.argv[2]), Path(sys.argv[3]))
        return 0
    if sys.argv[1:2] == ["check"]:
        old, upgraded, fresh, state, accepted = sys.argv[2:7]
        return check(old, upgraded, fresh, Path(state), Path(accepted))
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--old-code", type=Path, help=f"a folder with the files of {OLD}")
    args = parser.parse_args()
    return whole_run(args.old_code, ACCEPTED)


if __name__ == "__main__":
    sys.exit(main())
