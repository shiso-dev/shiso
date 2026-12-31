"""Make the wanted module states real. Run by hand, as the schema owner.

Order: lock, check dependencies, back up, then Install (migrate, data files), Disable, Delete
(migrate to zero, remove rows), the browser bundle beside the live one, a health check. Any
failure after the backup restores the database and the previous bundle, marks the modules
`failed` with the reason and writes an audit event (after the restore, which would erase it).
There is no automatic start or restart here.
"""

from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor

from base.accounts.models import ExternalId
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.audit.redaction import scrub_error_text
from base.modules import backup, files
from base.modules.backup import ApplyRefused
from base.modules.bundle import Bundle
from base.modules.models import Module
from base.view_engine import data_files, xml_views

S = Module.State


class ApplyFailed(Exception):
    """A step failed after the backup: the caller restores."""


@dataclass
class Wanted:
    install: list[str] = field(default_factory=list)  # dependencies first
    disable: list[str] = field(default_factory=list)
    delete: list[str] = field(default_factory=list)  # dependants first
    # what was confirmed of each install, as this run found it: a later yes is for a later run
    confirmed: dict[str, str] = field(default_factory=dict)

    @property
    def leaving(self) -> list[str]:
        return [*self.disable, *self.delete]

    @property
    def all(self) -> list[str]:
        return [*self.install, *self.leaving]


def wanted_now() -> Wanted:
    """What the rows ask for, ordered by the loaded modules' dependency order."""
    order = [m.name for m in settings.SHISO_MODULES]
    rows = {r.name: r for r in Module.objects.filter(state__in=(S.TO_INSTALL, S.TO_UNINSTALL))}
    names = sorted(rows, key=lambda n: order.index(n) if n in order else len(order))
    wanted = Wanted()
    for name in names:
        row = rows[name]
        if row.state == S.TO_INSTALL:
            wanted.install.append(name)
            wanted.confirmed[name] = row.confirmed_files
        elif row.delete_data:
            wanted.delete.insert(0, name)
        else:
            wanted.disable.append(name)
    return wanted


def check_files(wanted: Wanted, stop: type[Exception], before: str = "") -> None:
    """Are the files still those an administrator said Install to?"""
    paths = {m.name: m.path for m in settings.SHISO_FOUND_MODULES}
    again = "Open Modules, look at what is asked for and install again"
    if early := [name for name in wanted.install if not wanted.confirmed.get(name)]:
        raise stop(
            f"{before}{', '.join(early)} was asked for before SHISO showed what an add-on asks "
            f"for. {again}"
        )
    if changed := [
        name
        for name in wanted.install
        if name not in paths or not files.unchanged(paths[name], wanted.confirmed[name])
    ]:
        raise stop(
            f"{before}the files of {', '.join(changed)} changed after the install was confirmed. "
            f"{again}"
        )


NOTHING_DONE = "Not applied, nothing was changed: "


def check_dependencies(wanted: Wanted) -> None:
    """The checks the buttons made, made again; a refusal changes nothing."""
    loaded = {m.name for m in settings.SHISO_MODULES}
    rows = {r.name: r for r in Module.objects.all()}
    check_files(wanted, ApplyRefused, NOTHING_DONE)
    problems: list[str] = []
    for name in wanted.install:
        if name not in loaded:
            problems.append(f"{name} is not loaded by this process (use scripts/apply_modules.sh)")
        problems += [
            f"{name} needs {dep}, which is not installed or waiting to be"
            for dep in rows[name].depends
            if dep not in rows
            or not rows[dep].is_found
            or rows[dep].state not in (S.INSTALLED, S.TO_INSTALL)
        ]
    for name in wanted.leaving:
        problems += [
            f"{other.name} needs {name}"
            for other in rows.values()
            if name in other.depends
            and other.state in (S.INSTALLED, S.TO_INSTALL)
            and other.name not in wanted.leaving
        ]
    if problems:
        raise ApplyRefused(NOTHING_DONE + "; ".join(problems))


def _labels(module: Any) -> list[str]:
    return [a.label for a in django_apps.get_app_configs() if a.name in module.apps]


def _module(name: str) -> Any:
    return next(m for m in settings.SHISO_MODULES if m.name == name)


def _step(what: str, name: str, call: Any) -> None:
    try:
        call()
    except Exception as exc:
        raise ApplyFailed(f"{what} {name}: {exc}") from exc


def migrate_install(name: str) -> None:
    """Tables only; the data files load once every wanted module has its tables."""
    executor = MigrationExecutor(connection)
    labels = _labels(_module(name))
    executor.migrate([k for k in executor.loader.graph.leaf_nodes() if k[0] in labels])


def remove_rows(name: str) -> None:
    """The module's data-file rows (in any table) and its content types and permissions."""
    with transaction.atomic():
        by_model: dict[str, list[str]] = {}
        for ext in ExternalId.objects.filter(module=name):
            by_model.setdefault(ext.model, []).append(ext.res_id)
        for label, ids in by_model.items():
            try:
                model = django_apps.get_model(label)
            except LookupError:
                continue
            model._base_manager.filter(pk__in=ids).delete()
        ExternalId.objects.filter(module=name).delete()
        ContentType.objects.filter(app_label__in=_labels(_module(name))).delete()


def migrate_to_zero(name: str) -> None:
    for label in reversed(_labels(_module(name))):
        MigrationExecutor(connection).migrate([(label, None)])


def disable(name: str) -> None:
    Module.objects.filter(name=name).update(state=S.AVAILABLE, delete_data=False)


def mark_done(names: list[str]) -> None:
    Module.objects.filter(name__in=names, state=S.TO_INSTALL).update(state=S.INSTALLED)
    Module.objects.filter(name__in=names).update(failure="")


def health_check(wanted: Wanted, bundle: Bundle) -> None:
    """Django `check`, every migration of a staying module applied, the data files
    loaded, and the bundle in place."""
    call_command("check", verbosity=0)
    staying = {
        a for m in settings.SHISO_MODULES if m.name not in wanted.leaving for a in _labels(m)
    }
    executor = MigrationExecutor(connection)
    if [
        m
        for m, _ in executor.migration_plan(executor.loader.graph.leaf_nodes())
        if m.app_label in staying
    ]:
        raise ApplyFailed("Health check: a migration is not applied")
    known = {(e.module, e.name) for e in ExternalId.objects.filter(module__in=wanted.install)}
    for name in wanted.install:
        module = _module(name)
        for rel, path in xml_views.data_files(module):
            for el, _ in data_files.walk(xml_views.parsed(module, rel, path)):
                if (name, el.get("id", "")) not in known:
                    raise ApplyFailed(f"Health check: {name} {rel} was not loaded")
    if not bundle.present():
        raise ApplyFailed(f"Health check: no browser bundle at {bundle.live}")


def do_changes(wanted: Wanted, bundle: Bundle) -> None:
    for name in wanted.install:
        _step("migrate", name, partial(migrate_install, name))
    # One `migrate` now: it sends `post_migrate`, which loads every module's data files in order
    # (and the content types, permissions and module rows), once all the tables are there.
    _step(
        "load data of",
        ", ".join(wanted.install) or "-",
        lambda: call_command("migrate", verbosity=0),
    )
    for name in wanted.disable:
        _step("disable", name, partial(disable, name))
    for name in wanted.delete:
        _step("remove rows of", name, partial(remove_rows, name))
        _step("migrate to zero", name, partial(migrate_to_zero, name))
        _step("mark", name, partial(disable, name))
    _step("build assets for", "the bundle", lambda: build_bundle(wanted, bundle))
    check_files(wanted, ApplyFailed)  # migrations, data and browser files were read since
    mark_done(wanted.all)
    health_check(wanted, bundle)


def build_bundle(wanted: Wanted, bundle: Bundle) -> None:
    bundle.keep_assets_list()
    call_command("build_assets", output=str(bundle.assets_list), without=wanted.leaving)
    bundle.build()
    bundle.switch()


def fail(wanted: Wanted, reason: str, dump: Path) -> None:
    """After the restore: the reason on every module of the run, and one audit event each."""
    reason = scrub_error_text(reason)[:1000]
    Module.objects.filter(name__in=wanted.install).update(
        state=S.FAILED, failure=reason, delete_data=False
    )
    Module.objects.filter(name__in=wanted.leaving).update(
        state=S.INSTALLED, failure=reason, delete_data=False
    )
    for row in Module.objects.filter(name__in=wanted.all):
        audit.record(
            None,
            "module.apply_failed",
            row,
            outcome=AuditEvent.Outcome.FAILED,
            detail={"modules": ", ".join(wanted.all), "reason": reason, "backup": dump.name},
        )


def succeed(wanted: Wanted, dump: Path) -> None:
    for row in Module.objects.filter(name__in=wanted.all):
        audit.record(
            None,
            "module.applied",
            row,
            detail={"modules": ", ".join(wanted.all), "backup": dump.name},
        )


def apply_modules(write: Any = print) -> bool:
    """Returns False when nothing was waiting. Raises ApplyRefused (nothing changed),
    ApplyFailed (changed, restored, marked) or RestoreFailed (stay down)."""
    with backup.apply_lock():
        wanted = wanted_now()
        if not wanted.all:
            return False
        check_dependencies(wanted)
        dump = backup.take_backup()
        write(f"Backup: {dump}")
        try:
            check_files(wanted, ApplyRefused, NOTHING_DONE)  # the backup may have taken long
        except ApplyRefused:
            backup.finish_run()  # nothing to restore, so the next run is free
            raise
        bundle = Bundle(
            settings.SHISO_WEB_DIST,
            settings.SHISO_BUNDLE_COMMAND,
            Path(settings.BASE_DIR).parent,
            settings.SHISO_ASSETS_LIST,
        )
        try:
            do_changes(wanted, bundle)
        except Exception as exc:
            bundle.rollback()
            backup.restore_backup(dump)
            fail(wanted, str(exc), dump)
            backup.finish_run()
            # masked alone: a detail without a known end is cut to the end of its text
            why = scrub_error_text(str(exc))
            raise ApplyFailed(f"{why}. The database is restored from {dump}") from exc
        backup.finish_run()
        succeed(wanted, dump)
        return True
