"""What a deploy would do: from what the server said, what `source` said and what a person ticked.
No database and no server here. `build` makes the plan that is stored, `present` what a person
reads; both take only values."""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from django.core.exceptions import ValidationError

from server_config.effects import plan_effects
from source.compare import Comparison
from source.compare import Module as Change

# The client's own word (docs/protocol/agent-v1.md E.11): nothing but these shapes is taken.
DATABASE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}", re.ASCII)
MODULE = re.compile(r"[A-Za-z0-9_]{1,128}", re.ASCII)
VERSION = re.compile(r"([0-9A-Za-z][0-9A-Za-z.+~_-]{0,63})?", re.ASCII)
FOLDER = re.compile(r"\d{0,4}", re.ASCII)  # the agent names up to 1,024
PAGE_FROM = re.compile(r"[A-Za-z0-9_./-]{0,200}", re.ASCII)  # where a next page begins
# A large Odoo has 1,500 modules, a plan of 0.55 MB; ten times that (4.6 MB) still passes.
MOST_PLAN = 8 * 1024**2
# Installed modules counted over all databases: far above what a plan of that size is for.
MOST_MODULES = 100_000
MOST_FOLDER = 500  # bytes, the agent's own limit for a folder
STATES = ("installed", "to install", "to upgrade", "to remove", "uninstallable")
PENDING = ("to install", "to upgrade", "to remove")
UNUSED = ("tests", "static", "doc")  # changes in these alone need no update
SERIES = re.compile(r"\d+\.\d+", re.ASCII)
DATA_FOLDER = re.compile(r"/addons/\d+\.\d+$")  # `data_dir/addons/<series>`, which Odoo reads first
# Folders that stay: the one that holds Odoo's own modules, and Enterprise's.
KEPT_FOR = ("base", "web_enterprise")

CHOSEN, NEW_CODE = "Chosen by you", "New code"
FILES, HIGHER, NOT_UPDATED = "Files changed", "Higher version", "Changed, not updated"
QUIET, SAME = "Only tests, static files or documents changed", "Not changed"
NO_COPY = "The database user may not copy the database, so an update cannot be undone."
DEPENDENCIES = (
    "SHISO does not know the dependencies of Odoo's own modules, so it cannot name every module "
    "that Odoo installs or updates with these."
)
NO_DISK = "The free disk of the database server is not known. Check it before the deploy."
LOST = "The installed module {} is not in the new code."
TOO_LARGE = (
    f"This Odoo has more modules than SHISO plans a deploy for: its plan would be over "
    f"{MOST_PLAN // 1024**2} MB."
)
TOO_MANY = "This server names more modules than SHISO plans a deploy for."
LONG_FOLDER = (
    f"A folder of this Odoo has a path of over {MOST_FOLDER} bytes, which SHISO does not take."
)
DISK = (
    "{:,} MB of disk are free on the database server. SHISO does not know the size of the "
    "database, so check that a copy of it fits."
)


class Refused(Exception):
    """The server's answer names something that SHISO does not take; the text names it by its
    place, never by what it says."""


@dataclass(frozen=True)
class Installed:
    database: str
    name: str
    state: str
    version: str
    folder: str  # "" when no folder has the module


@dataclass(frozen=True)
class RepoModule:
    version: str
    depends: list[str]


@dataclass(frozen=True)
class Found:
    environment_id: int
    odoo_version: str
    installed: list[Installed]
    folders: list[str]  # Odoo's add-ons folders, in the order in which it looks into them
    own: set[str]  # the modules in Odoo's own folder
    comparison: Comparison
    repo: dict[str, RepoModule]  # what Odoo would load of the commit
    addons: list[str]  # its add-on folders, from the top of the code
    server: dict[str, Any]  # release, addons_path, conf, shared, unassigned
    mode: str  # the setting `deploy.modules`
    may_copy: bool
    free_mb: int | None


def read_installed(entries: Sequence[str], folders: Sequence[str]) -> list[Installed]:
    """`database/module,state,version,folder`, each part with its one form."""
    if len(entries) > MOST_MODULES:
        raise Refused(TOO_MANY)
    if any(len(folder.encode()) > MOST_FOLDER for folder in folders):
        raise Refused(LONG_FOLDER)
    found = []
    for place, entry in enumerate(entries, start=1):
        name, *rest = entry.split(",")
        database, _, module = name.partition("/")
        state, version, folder = rest if len(rest) == 3 else ("", "", "x")
        if not (
            DATABASE.fullmatch(database)
            and ".." not in database
            and MODULE.fullmatch(module)
            and state in STATES
            and VERSION.fullmatch(version)
            and FOLDER.fullmatch(folder)
            and (not folder or int(folder) < len(folders))
        ):
            raise Refused(f"The server's module number {place} is not one SHISO takes.")
        where = folders[int(folder)] if folder else ""
        found.append(Installed(database, module, state, version, where))
    return found


def read_names(names: Sequence[str]) -> set[str]:
    if len(names) > MOST_MODULES:
        raise Refused(TOO_MANY)
    if not all(MODULE.fullmatch(name) for name in names):
        raise Refused("A name in Odoo's own folder is not one SHISO takes.")
    return set(names)


def _number(version: str, series: str) -> tuple[int, ...]:
    """As Odoo compares them: a version without the series in front gets it."""
    full = version if version.startswith(f"{series}.") else f"{series}.{version}"
    return tuple(int(part) if part.isascii() and part.isdigit() else 0 for part in full.split("."))


def _used(files: Iterable[str]) -> bool:
    paths = (file.split("/") for file in files)
    return any(path[0] not in UNUSED and not path[-1].startswith("README") for path in paths)


def _row(
    found: Found, name: str, copies: Sequence[Installed], changed: Mapping[str, Change]
) -> dict[str, Any]:
    """An installed module that the commit has: whether it is ticked, and why."""
    match = SERIES.match(found.odoo_version)
    series = match[0] if match else found.odoo_version
    old = max(
        (one.version for one in copies),
        key=lambda version: _number(version, series),
    )
    new = found.repo[name].version
    higher = _number(new, series) > _number(old, series)
    change = changed.get(name)
    if found.comparison.everything_new:
        ticked, why = True, NEW_CODE
    elif higher:
        ticked, why = True, HIGHER
    elif change is None:
        ticked, why = False, SAME
    elif not _used(change.files):
        ticked, why = False, QUIET
    else:
        ticked = found.mode == "changed"
        why = FILES if ticked else NOT_UPDATED
    databases = sorted({one.database for one in copies})
    return {
        "name": name, "installed_version": old, "new_version": new, "ticked": ticked, "why": why,
        "databases": databases,
    }  # fmt: skip


def _release(environment_id: int) -> str:
    """The folder whose releases a deploy replaces."""
    return f"/opt/shiso/envs/{environment_id}/"


def _linked(path: str, release: str) -> str:
    """The folder in one form: no "//", "." or closing "/", and a release as the link names it
    (Odoo can say the release that `current` leads to). ".." stays: behind a link it leads
    elsewhere."""
    plain = str(PurePosixPath("/" + path.lstrip("/")))
    return re.sub(rf"^{re.escape(release)}releases/[^/]+(?=/|$)", f"{release}current", plain)


def _replaced(folder: str, release: str) -> bool:
    return folder.startswith(release) and ".." not in folder.split("/")


def _forms(found: Found) -> dict[str, str]:
    """Each folder text of the answers in its one form. Built once: a server can name one long
    folder for every module."""
    release = _release(found.environment_id)
    texts = {one.folder for one in found.installed} | {*found.folders, *found.server["addons_path"]}
    return {text: _linked(text, release) for text in texts}


def _folders(found: Found, forms: Mapping[str, str]) -> list[dict[str, Any]]:
    """The folders of `addons_path` now, each once. Old releases are replaced, Odoo and Enterprise
    stay, and a person ticks which other ones go. A folder that Odoo itself does not name, a link
    for one, cannot go: SHISO cannot tell which modules it brings."""
    release = _release(found.environment_id)
    inside: dict[str, set[str]] = {}
    keep = set()
    for one in found.installed:
        folder = forms[one.folder]
        inside.setdefault(folder, set()).add(one.name)
        if one.name in KEPT_FOR:
            keep.add(folder)
    known = {forms[path] for path in found.folders}
    paths: dict[str, str] = {}
    for path in found.server["addons_path"]:
        paths.setdefault(forms[path], path)
    return [
        {
            "path": path,
            "replaced": _replaced(folder, release),
            "can_remove": not _replaced(folder, release) and folder in known - keep,
            "modules": sorted(inside.get(folder, ())),
        }
        for folder, path in paths.items()
    ]


def _stops(found: Found, forms: Mapping[str, str]) -> list[str]:
    """What stops a deploy whatever a person ticks."""
    stops = []
    for name in sorted({one.name for one in found.installed if one.state in PENDING}):
        stops.append(f"The module {name} has an installation or update that has not run.")
    release = _release(found.environment_id)
    copies = {
        one.name
        for one in found.installed
        if one.name in found.repo and DATA_FOLDER.search(forms[one.folder])
    }
    for name in sorted(copies):
        stops.append(
            f"The module {name} has a copy in the data folder, which Odoo reads before the new "
            "code. Remove that copy."
        )
    old = {one.name for one in found.installed if _replaced(forms[one.folder], release)}
    stops += [LOST.format(name) for name in sorted(old - found.repo.keys() - found.own)]
    return stops


def _remarks(found: Found) -> list[str]:
    remarks = [DEPENDENCIES]
    for name in sorted({one.name for one in found.installed} & found.repo.keys() & found.own):
        remarks.append(f"Odoo's own module {name} is loaded, never the project's copy.")
    if found.comparison.everything_new:
        remarks.append(found.comparison.everything_new)
    remarks.append(NO_DISK if found.free_mb is None else DISK.format(found.free_mb))
    return remarks


def build(found: Found) -> dict[str, Any]:
    """The plan as it is stored: only values, the same ones for the same answers."""
    changed = {module.name: module for module in found.comparison.changed}
    installed = {one.name for one in found.installed if one.state != "uninstallable"}
    of_commit = sorted(installed & found.repo.keys() - found.own)
    current = f"{_release(found.environment_id)}current/code"
    copies: dict[str, list[Installed]] = {}
    for one in found.installed:
        copies.setdefault(one.name, []).append(one)
    forms = _forms(found)
    plan = {
        "environment_id": found.environment_id,
        "odoo_version": found.odoo_version,
        "modules": [_row(found, name, copies[name], changed) for name in of_commit],
        "installed": sorted(installed),
        "own": sorted(found.own),
        "repo": {name: module.depends for name, module in sorted(found.repo.items())},
        "folders": _folders(found, forms),
        "new_folders": [f"{current}/{folder}".rstrip("/") for folder in found.addons],
        "packages": [
            {"name": p.name, "old": p.old_rule, "new": p.new_rule}
            for p in found.comparison.packages
        ],
        "server": found.server,
        "may_copy": found.may_copy,
        "stops": _stops(found, forms),
        "remarks": _remarks(found),
    }
    if len(json.dumps(plan)) > MOST_PLAN:
        raise Refused(TOO_LARGE)
    return plan


def _reaching(start: set[str], next_of: Mapping[str, Sequence[str]]) -> set[str]:
    """All that `start` leads to, `start` not included."""
    seen, left = set(start), list(start)
    while left:
        for name in next_of.get(left.pop(), ()):
            if name not in seen:
                seen.add(name)
                left.append(name)
    return seen - start


def _also(plan: Mapping[str, Any], ticked: set[str]) -> tuple[list[str], list[str]]:
    """(the installed modules that Odoo updates too, the new ones that it installs)."""
    repo, installed = plan["repo"], set(plan["installed"])
    dependents: dict[str, list[str]] = {}
    for name, depends in repo.items():
        for dependency in depends:
            dependents.setdefault(dependency, []).append(name)
    updated = _reaching(ticked, dependents) & installed
    new = _reaching(ticked | updated, repo) - installed
    return sorted(updated), sorted(new)


def _changes(plan: Mapping[str, Any], removed: set[str]) -> list[dict[str, Any]]:
    """What changes on the server, as the signed order will say it."""
    old = [f for f in plan["folders"] if not f["replaced"] and f["path"] not in removed]
    after = [*plan["new_folders"], *(f["path"] for f in old)]
    server = plan["server"]
    kept = {
        "environment": str(plan["environment_id"]),
        "release": server["release"],
        "addons_path": [f["path"] for f in plan["folders"]],
        "conf": server["conf"],
        "odoo_conf_fingerprint": "",  # kept beside the plan, and shown to nobody
        "shared": server["shared"],
        "unassigned": server["unassigned"],
        "wanted": {"release": server["wanted_release"], "addons_path": after},
    }
    if "addons_path_reason" in server:
        kept["addons_path_reason"] = server["addons_path_reason"]
    words = ("what", "file", "before", "after")
    return [{key: effect[key] for key in words} for effect in plan_effects(kept)]


def _missing(plan: Mapping[str, Any], removed: set[str]) -> list[str]:
    """Installed modules whose folder a person ticked away, and that nothing else brings."""
    have = plan["repo"].keys() | set(plan["own"])
    lost = {
        name
        for folder in plan["folders"]
        if folder["path"] in removed
        for name in folder["modules"]
        if name not in have
    }
    return [LOST.format(name) for name in sorted(lost)]


def present(plan: Mapping[str, Any], ticks: Mapping[str, Any]) -> dict[str, Any]:
    """The plan with a person's ticks: every word that the deployment's page shows."""
    chosen = ticks.get("modules", {})
    folders = ticks.get("folders", {})
    removable = {f["path"] for f in plan["folders"] if f["can_remove"]}
    removed = {path for path, keep in folders.items() if not keep} & removable
    modules = [
        {**row, "ticked": chosen[row["name"]], "why": CHOSEN} if row["name"] in chosen else row
        for row in plan["modules"]
    ]
    all_modules = bool(ticks.get("all_modules"))
    ticked = {row["name"] for row in modules if row["ticked"]}
    updated, new = _also(plan, ticked)
    stops = [*plan["stops"], *_missing(plan, removed)]
    if (ticked or all_modules) and not plan["may_copy"]:
        stops.append(NO_COPY)
    try:
        changes = _changes(plan, removed)
    except ValidationError as error:  # the server's reason why its folders cannot change
        changes, stops = [], [*stops, *error.messages]
    return {
        "odoo_version": plan["odoo_version"],
        "modules": modules,
        "all_modules": all_modules,
        "also_updated": [name for name in updated if name not in ticked],
        "will_be_installed": new,
        "folders": [
            {
                "path": f["path"],
                "can_remove": f["can_remove"],
                "kept": not f["replaced"] and f["path"] not in removed,
            }
            for f in plan["folders"]
        ],
        "changes": changes,
        "packages": plan["packages"],
        "stops": stops,
        "remarks": plan["remarks"],
        "lost_ticks": sorted(
            (chosen.keys() - {row["name"] for row in plan["modules"]})
            | (folders.keys() - removable)
        ),
    }
