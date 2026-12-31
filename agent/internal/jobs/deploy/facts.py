# What `shiso-agent job run facts` asks the service's own Python. It runs as Odoo's user, loads no
# add-on and writes nothing but one line of JSON. Its caller believes none of it unchecked and shows
# none of its errors: the database password of odoo.conf is in here, and goes to PostgreSQL only.
import json
import os
import sys


def main():
    job = json.load(sys.stdin)
    # As when Python starts the service's script.
    sys.path[0] = os.path.dirname(os.path.realpath(job["odoo"]))
    import odoo.addons
    import odoo.release

    own = list(odoo.addons.__path__)  # Odoo's own folders, before odoo.conf adds any
    from odoo.modules.module import initialize_sys_path
    from odoo.tools.config import config

    # Reads odoo.conf and the environment as Odoo does, and leaves its logging alone.
    parse = getattr(config, "_parse_config", None) or config.parse_config
    parse(["-c", job["conf"], *job["options"]])
    initialize_sys_path()
    answer = {"version": odoo.release.version, "own": own}
    # Only folders that are there: Odoo 18 makes one of any line below addons_path,
    # and that line can be a password.
    answer["folders"] = [folder for folder in odoo.addons.__path__ if os.path.isdir(folder)]
    if job["question"] == "modules":
        answer["databases"], answer["may_copy"] = [], True
        for number, database in enumerate(job["databases"]):
            try:
                rows, may_copy = modules(job, config, database)
            except Exception:  # which one, and nothing of why
                answer = {"failed": number}
                break
            answer["databases"].append(rows)
            answer["may_copy"] = answer["may_copy"] and may_copy
    print(json.dumps(answer))


def modules(job, config, database):
    import psycopg2

    connection = psycopg2.connect(
        dbname=database,
        # The list has the role as the command line and odoo.conf give it together.
        user=job["role"],
        password=config.get("db_password") or None,
        host=config.get("db_host") or job["socket"],
        # There is no name server; host stays the name, which TLS checks.
        hostaddr=job["address"] or None,
        port=job["port"],
        sslmode=config.get("db_sslmode") or None,
        connect_timeout=10,
    )
    try:
        connection.set_session(readonly=True)
        connection.set_client_encoding("UTF8")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT name, state, latest_version FROM public.ir_module_module"
                " WHERE state <> 'uninstalled' ORDER BY id"
            )
            found = cursor.fetchmany(job["most"] + 1)
            rows = [[name, state, version or ""] for name, state, version in found]
            # To copy a database a role has to be allowed to create one,
            # and to own the one it copies.
            cursor.execute(
                "SELECT r.rolsuper OR r.rolcreatedb AND EXISTS"
                " (SELECT FROM pg_catalog.pg_database d"
                " WHERE d.datname = pg_catalog.current_database()"
                " AND (d.datistemplate OR pg_catalog.pg_has_role(d.datdba, 'USAGE')))"
                " FROM pg_catalog.pg_roles r WHERE r.rolname = current_user"
            )
            return rows, cursor.fetchone()[0]
    finally:
        connection.close()


main()
