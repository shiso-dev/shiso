"""Rewrite stored screen keys when a node's identity changes (decision 0161, point 15).

`renames` maps a list view's name to {old node key: new node key}. A person's chosen columns are
stored by node key, so they follow the rename; a key the map does not name is left alone. Each app
that moves to XML passes its own map from its own migration.
"""

from typing import Any


def rename_columns(apps: Any, renames: dict[str, dict[str, str]], reverse: bool = False) -> None:
    ColumnPreference = apps.get_model("accounts", "ColumnPreference")
    for view_key, table in renames.items():
        table = {new: old for old, new in table.items()} if reverse else table
        for row in ColumnPreference.objects.filter(view_key=view_key):
            columns = list(dict.fromkeys(table.get(key, key) for key in row.columns))
            if columns != row.columns:
                row.columns = columns
                row.save(update_fields=["columns"])
