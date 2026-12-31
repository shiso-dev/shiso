# What the private check asks the service's own Python: has every stored field that a module of the
# release defines its column? A release with a new field needs a module update, which this deploy does
# not make. It runs as Odoo's user, loads the add-ons as Odoo does, and writes one line of JSON.
import json
import os
import sys


def main():
    job = json.load(sys.stdin)
    # Add-ons can print: their output goes nowhere.
    answer, nowhere = os.dup(1), os.open(os.devnull, os.O_WRONLY)
    os.dup2(nowhere, 1)
    os.dup2(nowhere, 2)
    # As when Python starts the service's script.
    sys.path[0] = os.path.dirname(os.path.realpath(job["odoo"]))
    from odoo.modules.module import initialize_sys_path
    from odoo.modules.registry import Registry
    from odoo.tools.config import config

    parse = getattr(config, "_parse_config", None) or config.parse_config
    parse(["-c", job["conf"], *job["options"]])
    initialize_sys_path()
    release = os.path.realpath(job["current"]) + os.sep
    missing = without_column(Registry(job["database"]), release)
    os.write(answer, json.dumps({"missing": missing}).encode())
    os._exit(0)  # a thread of an add-on does not keep it


def without_column(registry, release):
    with registry.cursor() as cursor:
        cursor.execute(
            "SELECT table_name, column_name FROM information_schema.columns"
            " WHERE table_schema = current_schema()"
        )
        columns = set(cursor.fetchall())

    def of_release(name):
        module = sys.modules.get(f"odoo.addons.{name}")
        return module is not None and os.path.realpath(module.__path__[0]).startswith(release)

    missing = 0
    for model in registry.values():
        if model._abstract or not model._auto:  # no table of its own that Odoo makes
            continue
        for field in model._fields.values():
            if not (field.store and field.column_type) or (model._table, field.name) in columns:
                continue
            modules = getattr(field, "_modules", None) or [getattr(field, "_module", None)]
            missing += any(of_release(name) for name in modules)
    return missing


main()
