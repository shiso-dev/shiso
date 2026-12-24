"""What Install, Disable and Delete would do, and why one is refused.

Pure reads: the buttons record the wanted state (`services.py`); nothing here changes a row.
"""

import hashlib
from typing import Any, cast

from django.apps import apps
from django.conf import settings
from django.db.models import Model

from base.modules import changes
from base.modules.models import Module

S = Module.State
VERBS = ("install", "disable", "delete_data", "cancel_change")
WAITING = "This module has a change waiting to be applied. Cancel it first."


def _names(names: list[str]) -> str:
    return ", ".join(sorted(names))


def dependants(row: Module) -> list[str]:
    """The installed (or about to be) modules that need this one."""
    return sorted(
        other.name
        for other in Module.objects.filter(state__in=(S.INSTALLED, S.TO_INSTALL))
        if row.name in other.depends
    )


def install_plan(row: Module) -> tuple[list[str], list[str]]:
    """The modules to install, dependencies first, and the dependencies that cannot be had."""
    rows = {m.name: m for m in Module.objects.all()}
    order: list[str] = []
    seen: set[str] = set()  # also ends a dependency cycle instead of looping
    missing: list[str] = []

    def visit(module: Module) -> None:
        if module.name in seen:
            return
        seen.add(module.name)
        for name in module.depends:
            dep = rows.get(name)
            if dep is None or not dep.is_found or dep.state == S.TO_UNINSTALL:
                missing.append(name)
            elif dep.state != S.INSTALLED:
                visit(dep)
        order.append(module.name)

    visit(row)
    return order, sorted(set(missing))


def asked(row: Module) -> dict[str, changes.OnDisk]:
    """What each module of the install plan does, from its files as they are now. After one that
    cannot be read, the ones that follow only repeat its reason. Kept on the row, which lives as
    long as one request: its buttons, its list and Install read the files once."""
    if (kept := vars(row).get("_asked")) is not None:
        return cast(dict[str, changes.OnDisk], kept)
    found: dict[str, changes.OnDisk] = {}
    error = ""
    for name in install_plan(row)[0]:
        found[name] = changes.OnDisk(error=error) if error else changes.on_disk(name)
        error = found[name].error
    vars(row)["_asked"] = found
    return found


def files_digest(asked: dict[str, changes.OnDisk]) -> str:
    """One value for the files of the whole plan; the form carries it from its reader to Install."""
    if any(disk.error for disk in asked.values()):
        return ""
    return hashlib.sha256(repr([(n, d.digest) for n, d in asked.items()]).encode()).hexdigest()


def confirmed(row: Module) -> bool:
    """Are the files still those an administrator said Install to?"""
    return bool(row.confirmed_files) and asked(row)[row.name].digest == row.confirmed_files


def offered(row: Module, verb: str) -> bool:
    if verb == "install":
        waits = row.state == S.TO_INSTALL and not confirmed(row)  # changed since: ask again
        return row.is_found and (row.state in (S.AVAILABLE, S.FAILED) or waits)
    if verb == "cancel_change":
        return row.state in (S.TO_INSTALL, S.TO_UNINSTALL)
    return row.state == S.INSTALLED and not row.is_core


def _install_refusal(row: Module) -> str | None:
    _, missing = install_plan(row)
    if missing:
        return f"Cannot install {row.name}: it needs {_names(missing)}, which cannot be had."
    for name, disk in asked(row).items():
        if disk.error:
            return f"Cannot read the files of {name}: {disk.error}."
    return None


def refusal(row: Module, verb: str) -> str | None:
    """The reason the verb is refused for this row, or None."""
    leaving = verb in ("disable", "delete_data")
    if leaving and row.is_core:
        return f"Core modules cannot be {'disabled' if verb == 'disable' else 'deleted'}."
    if verb == "cancel_change":
        return None if offered(row, verb) else "There is no waiting change to cancel."
    if not offered(row, verb):
        if row.state in (S.TO_INSTALL, S.TO_UNINSTALL):
            return WAITING
        if verb == "install":
            return "Its folder is not found." if not row.is_found else "It is already installed."
        return "Only an installed module can be changed this way."
    if leaving:
        if found := dependants(row):
            word = "disable" if verb == "disable" else "delete"
            return f"Cannot {word} {row.name}: these modules depend on it: {_names(found)}."
        return None
    return _install_refusal(row)


def offered_actions(row: Module) -> dict[str, str | None]:
    """The verbs to show on the form, each with its refusal (None: allowed)."""
    return {verb: refusal(row, verb) for verb in VERBS if offered(row, verb)}


def delete_plan(name: str) -> list[dict[str, Any]]:
    """The tables a Delete would remove, with their row counts (from the module's models)."""
    found = next((m for m in settings.SHISO_MODULES if m.name == name), None)
    if found is None:
        return []
    counts: dict[str, int] = {}
    for app in apps.get_app_configs():
        if app.name not in found.apps:
            continue
        for model in app.get_models():
            counts[model._meta.db_table] = model._base_manager.count()
            for field in model._meta.local_many_to_many:
                through = cast(type[Model], field.remote_field.through)
                if through._meta.auto_created:
                    counts[through._meta.db_table] = through._base_manager.count()
    return [{"table": table, "rows": rows} for table, rows in sorted(counts.items())]
