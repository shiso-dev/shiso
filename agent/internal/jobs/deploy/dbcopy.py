# What `shiso-agent job run try-copy` has the service's own Python do: look whether the databases
# of an order can be copied, copy them, put them back, or drop the copies, as Odoo's database
# role, connected to the database "postgres" only. It prints one line of JSON. A copy is never
# written over, and no copy or old database ever takes a connection, so no scheduled action runs
# on one. The database password of odoo.conf is in here, and goes to PostgreSQL only.
import json
import os
import sys
import time

GONE_WITHIN = 60  # seconds that an ended connection may take to go
# These hold a list, which a quoted value would turn into one entry of that list.
LIST_SETTINGS = (
    "local_preload_libraries",
    "search_path",
    "session_preload_libraries",
    "temp_tablespaces",
)
BROKEN = -2  # the connection limit that an interrupted DROP DATABASE leaves


class Stop(Exception):
    def __init__(self, word, database=None):
        super().__init__(word)
        self.word, self.database = word, database


def main():
    job = json.load(sys.stdin)
    # As when Python starts the service's script.
    sys.path[0] = os.path.dirname(os.path.realpath(job["odoo"]))
    import odoo.addons  # noqa: F401 -- Odoo is loaded in the order of facts.py
    import odoo.release  # noqa: F401
    from odoo.tools.config import config

    parse = getattr(config, "_parse_config", None) or config.parse_config
    parse(["-c", job["conf"], *job["options"]])
    said = []
    answer = {"result": "done", "database": None, "said": said}
    try:
        run(job, config, said)
    except Stop as stop:
        answer["result"], answer["database"] = stop.word, stop.database
    print(json.dumps(answer))


def run(job, config, said):
    import psycopg2

    try:
        connection = psycopg2.connect(
            dbname="postgres",
            user=job["role"],
            password=config.get("db_password") or None,
            host=config.get("db_host") or job["socket"],
            hostaddr=job["address"] or None,
            port=job["port"],
            sslmode=config.get("db_sslmode") or None,
            connect_timeout=10,
            application_name=job["program"],
            # What is given at the start counts over the settings of the role.
            options=f"-c statement_timeout={job['minutes']}min -c search_path=pg_catalog",
        )
        connection.autocommit = True  # CREATE DATABASE runs in no transaction
        connection.set_client_encoding("UTF8")
        with connection.cursor() as cursor:
            end_leftovers(cursor, job["program"])
            verbs = {"look": look, "copy": copy, "put_back": put_back, "drop": drop}
            verbs[job["verb"]](cursor, job["databases"], said)
    except psycopg2.Error as error:
        said.append(reason(error))
        raise Stop("copy_failed") from None


def reason(error):
    """What PostgreSQL said, in one line. An error of the connection has no such line."""
    primary = error.diag.message_primary or "no connection to PostgreSQL"
    return f"{primary} ({error.pgcode or '-'})"


def word_for(error):
    return {
        "55006": "database_in_use",
        "42P04": "copy_in_the_way",
        "42501": "no_right_to_copy",
        "57014": "time_limit",
    }.get(error.pgcode, "copy_failed")


def rows(cursor, query, *values):
    cursor.execute(query, values or None)
    return cursor.fetchall()


def statement(cursor, text, *names):
    from psycopg2 import sql

    cursor.execute(sql.SQL(text).format(*[sql.Identifier(name) for name in names]))


def databases(cursor):
    """name -> (takes connections, connection limit, owner)"""
    found = rows(
        cursor,
        "SELECT datname, datallowconn, datconnlimit, pg_catalog.pg_get_userbyid(datdba)"
        " FROM pg_catalog.pg_database",
    )
    return {name: tuple(rest) for name, *rest in found}


def unclear(i, d, there, said):
    """A person has to look: say what was found of the database, its copy and the old one."""
    found = []
    for name in (d["name"], d["copy"], d["old"]):
        if name not in there:
            found.append(f"{name!r} not there")
            continue
        opened, limit, owner = there[name]
        state = "broken" if limit == BROKEN else "open" if opened else "closed"
        found.append(f"{name!r} {state}, owner {owner!r}")
    said.append("; ".join(found))
    return Stop("database_unclear", i)


def wait_until_gone(cursor, query, *values):
    end = time.monotonic() + GONE_WITHIN
    while rows(cursor, query, *values):
        if time.monotonic() > end:
            raise Stop("time_limit")
        time.sleep(0.1)


def end_leftovers(cursor, program):
    """A CREATE DATABASE goes on in the server after its client has died: end it first,
    else a copy can appear after it was said that there is none."""
    mine = (
        " FROM pg_catalog.pg_stat_activity WHERE application_name = %s"
        " AND usename = current_user AND pid <> pg_catalog.pg_backend_pid()"
    )
    rows(cursor, "SELECT pg_catalog.pg_terminate_backend(pid)" + mine, program)
    wait_until_gone(cursor, "SELECT pid" + mine, program)


def in_use(said, name, others):
    for program, role, address in others:
        said.append(
            f"{name!r} is in use by the program {program!r}, role {role!r},"
            f" address {address or 'not shown'}"
        )


def look(cursor, order, said):
    """The databases are there and take connections, and no name of ours is taken.
    A closed or broken one would never let its copy be dropped."""
    there = databases(cursor)
    for i, d in enumerate(order):
        if d["copy"] in there or d["old"] in there:
            raise Stop("copy_in_the_way", i)
        found = there.get(d["name"])
        if not found or not found[0] or found[1] == BROKEN:
            raise unclear(i, d, there, said)
    return there


def copy(cursor, order, said):
    there = look(cursor, order, said)
    may = rows(
        cursor,
        "SELECT rolcreatedb OR rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user",
    )
    if not may[0][0]:
        raise Stop("no_right_to_copy", 0)
    for i, d in enumerate(order):
        copy_one(cursor, i, d["name"], d["copy"], there[d["name"]][2], said)


def copy_one(cursor, i, name, copied, owner, said):
    import psycopg2

    # Nobody is thrown out: it can be the client's own import.
    others = rows(
        cursor,
        "SELECT application_name, usename, pg_catalog.host(client_addr)"
        " FROM pg_catalog.pg_stat_activity"
        " WHERE datname = %s AND usename IS NOT NULL",
        name,
    )
    if others:
        in_use(said, name, others)
        raise Stop("database_in_use", i)
    strategy = " STRATEGY FILE_COPY" if cursor.connection.server_version >= 150000 else ""
    try:
        statement(
            cursor,
            "CREATE DATABASE {} TEMPLATE {} OWNER {} ALLOW_CONNECTIONS false" + strategy,
            copied,
            name,
            owner,
        )
    except psycopg2.Error as error:
        said.append(reason(error))
        raise Stop(word_for(error), i) from None
    # Settings and rights are not copied by PostgreSQL. When they cannot be made equal
    # it is said now, before anything is updated, and not when the copy is needed.
    try:
        make_equal(cursor, name, copied)
    except psycopg2.Error as error:
        said.append(reason(error))
        raise Stop("copy_not_equal", i) from None
    if rights(cursor, name) != rights(cursor, copied):
        raise Stop("copy_not_equal", i)


def rights(cursor, name):
    """Owner, connection limit, rights and settings of a database."""
    of = " FROM pg_catalog.pg_database d WHERE d.datname = %s"
    basic = rows(
        cursor,
        # PostgreSQL drops no template, so a copy of one is not equal to it.
        "SELECT pg_catalog.pg_get_userbyid(d.datdba), d.datconnlimit, d.datistemplate" + of,
        name,
    )
    granted = rows(
        cursor,
        "SELECT a.grantor, a.grantee, pg_catalog.pg_get_userbyid(a.grantee),"
        " a.privilege_type, a.is_grantable"
        " FROM pg_catalog.pg_database d, pg_catalog.aclexplode(coalesce("
        "d.datacl, pg_catalog.acldefault('d', d.datdba))) a"
        " WHERE d.datname = %s ORDER BY 1, 2, 4, 5",
        name,
    )
    settings = rows(
        cursor,
        "SELECT r.rolname, s.setconfig FROM pg_catalog.pg_db_role_setting s"
        " JOIN pg_catalog.pg_database d ON d.oid = s.setdatabase"
        " LEFT JOIN pg_catalog.pg_roles r ON r.oid = s.setrole"
        " WHERE d.datname = %s ORDER BY s.setrole",
        name,
    )
    return basic, granted, settings


def make_equal(cursor, name, copied):
    basic, granted, settings = rights(cursor, name)
    limit = basic[0][1]
    if limit != -1:
        statement(cursor, "ALTER DATABASE {} CONNECTION LIMIT " + str(int(limit)), copied)
    if granted != rights(cursor, copied)[1]:
        statement(cursor, "REVOKE ALL ON DATABASE {} FROM PUBLIC", copied)
        statement(cursor, "REVOKE ALL ON DATABASE {} FROM {}", copied, basic[0][0])
        for _grantor, grantee, role, privilege, grantable in granted:
            # CONNECT, CREATE or TEMPORARY, as PostgreSQL itself names them.
            if privilege not in ("CONNECT", "CREATE", "TEMPORARY"):
                continue  # the comparison afterwards then fails
            text = "GRANT " + privilege + " ON DATABASE {} TO " + ("{}" if grantee else "PUBLIC")
            if grantable:
                text += " WITH GRANT OPTION"
            statement(cursor, text, copied, *([role] if grantee else []))
    for role, values in settings:
        for value in values:
            set_one(cursor, copied, role, *value.split("=", 1))


def set_one(cursor, copied, role, key, value):
    from psycopg2 import sql

    parts = sql.SQL(".").join(sql.Identifier(part) for part in key.split("."))
    target = sql.SQL("ALTER DATABASE {}").format(sql.Identifier(copied))
    if role is not None:
        target = sql.SQL("ALTER ROLE {} IN DATABASE {}").format(
            sql.Identifier(role), sql.Identifier(copied)
        )
    if key not in LIST_SETTINGS:
        cursor.execute(sql.SQL("{} SET {} TO {}").format(target, parts, sql.Literal(value)))
        return
    cursor.execute("SELECT pg_catalog.set_config(%s, %s, false)", (key, value))
    cursor.execute(sql.SQL("{} SET {} FROM CURRENT").format(target, parts))
    cursor.execute(sql.SQL("RESET {}").format(parts))


def put_back(cursor, order, said):
    """What is there decides what is done next. The names say how far it came, so
    nothing is put back twice. Nothing is dropped here: the old database stays until
    root has seen the exchange and has marked it."""
    import psycopg2

    for i, d in enumerate(order):
        try:
            exchange(cursor, i, d, said)
        except psycopg2.Error as error:
            said.append(reason(error))
            raise Stop(word_for(error), i) from None


def exchange(cursor, i, d, said):
    """Puts the copy in the place of the database and opens it."""
    name, copied, old = d["name"], d["copy"], d["old"]
    back = d.get("back")  # root saw this database back
    there = databases(cursor)
    has = (name in there, copied in there, old in there)
    # A copy of ours is closed and whole: any other database of that name is not one.
    whole = copied not in there or (not there[copied][0] and there[copied][1] != BROKEN)
    # A database that stays as it is has to be whole itself.
    if has in ((True, False, True), (True, False, False)) and there[name][1] == BROKEN:
        raise unclear(i, d, there, said)
    if has == (True, True, False) and whole and not back:
        # Closed first, so that nobody comes back; an old database is never open.
        statement(cursor, "ALTER DATABASE {} ALLOW_CONNECTIONS false", name)
        end_connections(cursor, i, name, said)
        statement(cursor, "ALTER DATABASE {} RENAME TO {}", name, old)
        has = (False, True, True)
    if has == (False, True, True) and whole and not back:
        statement(cursor, "ALTER DATABASE {} RENAME TO {}", copied, name)
        has = (True, False, True)
    if has == (True, False, True):
        statement(cursor, "ALTER DATABASE {} ALLOW_CONNECTIONS true", name)
    # Alone and without the mark, its copy was lost.
    elif not (has == (True, False, False) and back):
        raise unclear(i, d, there, said)


def end_connections(cursor, i, name, said):
    import psycopg2

    to_it = (
        " FROM pg_catalog.pg_stat_activity WHERE datname = %s"
        " AND usename IS NOT NULL AND pid <> pg_catalog.pg_backend_pid()"
    )
    try:
        rows(cursor, "SELECT pg_catalog.pg_terminate_backend(pid)" + to_it, name)
        wait_until_gone(cursor, "SELECT pid" + to_it, name)
    except (psycopg2.errors.InsufficientPrivilege, Stop):
        # A superuser's, or a role's that ours is no member of, or one that stays.
        others = rows(
            cursor,
            "SELECT application_name, usename, pg_catalog.host(client_addr)" + to_it,
            name,
        )
        in_use(said, name, others)
        raise Stop("database_in_use", i) from None


def drop(cursor, order, said):
    """Copies and old databases go; each is tried, and the first that stays is named."""
    kept = []
    for i, d in enumerate(order):
        word = drop_one(cursor, i, d, said)
        if word:
            kept.append((word, i))
    if kept:
        raise Stop(*kept[0])


def drop_one(cursor, i, d, said):
    """-> nothing, or why something of this database stays"""
    import psycopg2

    there = databases(cursor)
    name = d["name"]
    # The copy and the old database can be all that is left of it: they go only beside
    # a database that is whole and open, and an old one only once root has seen it.
    whole = name in there and there[name][0] and there[name][1] != BROKEN
    if not whole or d["old"] in there and not d.get("back"):
        return unclear(i, d, there, said).word
    word = None
    for target in (d["copy"], d["old"]):
        if target not in there:
            continue
        if there[target][0]:
            said.append(f"{target!r} takes connections, so SHISO does not drop it")
        else:
            try:
                statement(cursor, "DROP DATABASE {}", target)
                continue
            except psycopg2.Error as error:
                said.append(reason(error))
        word = "not_dropped"
    return word


main()
