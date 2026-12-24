"""What SHISO itself wrote on a server is no drift: the writer of a finished job says so here, and
the scans compare with that. The environment's `current/` is SHISO's from then on."""

import json
from datetime import datetime
from typing import Any

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from base.accounts.services import system_actor
from base.audit import services as audit
from base.audit.redaction import scrub_secrets
from discovery.models import DriftProposal, Resource, Scan

KEY = "own_change"  # in `Resource.evidence`: when SHISO last wrote, and for which environment
FOLDERS = ("addons_path", "addons", "duplicates")


@transaction.atomic
def record_addons_path(host_id: int, unit: str, environment_id: int, folders: list[str]) -> None:
    """A finished job put these add-ons folders into the configuration of the Odoo `unit`: the
    service shows them at once, and open proposals about them are out of date."""
    runtimes = Resource.objects.select_for_update().filter(
        host_id=host_id, kind=Resource.Kind.RUNTIME, flavor="systemd", attributes__unit=unit
    )
    for runtime in runtimes.order_by("pk"):
        known = {entry["path"]: entry for entry in runtime.attributes.get("addons") or []}
        # shortcut: the number of modules of a new folder is not known until it is adopted again
        unknown = {"status": "ok", "module_count": None}
        addons = [known.get(path, {"path": path, **unknown}) for path in folders]
        runtime.attributes = {**runtime.attributes, "addons_path": folders, "addons": addons}
        written = {"at": timezone.now().isoformat(), "environment": environment_id}
        runtime.evidence = {**runtime.evidence, KEY: written}
        runtime.save(update_fields=["attributes", "evidence"])
        _close(runtime)


def _close(runtime: Resource) -> None:
    for proposal in runtime.proposals.filter(state=DriftProposal.State.OPEN):
        ended = {k: change for k, change in proposal.changes.items() if k in FOLDERS}
        if not ended:
            continue
        _trace(runtime, proposal, ended)
        rest = {k: change for k, change in proposal.changes.items() if k not in ended}
        if not rest:
            proposal.delete()
        else:
            proposal.changes = rest
            proposal.save(update_fields=["changes"])


def _trace(runtime: Resource, proposal: DriftProposal, ended: dict[str, Any]) -> None:
    """A change by hand may be among what ends here: it must not vanish unseen."""
    audit.record(
        system_actor(), "discovery.proposal_closed_own_change", proposal,
        client=runtime.environment.client if runtime.environment else None,
        detail={"resource_id": runtime.pk, "kind": runtime.kind, "name": runtime.name,
                # not cut short: with the proposal gone, this is the only trace of the folders
                "changes": scrub_secrets(json.dumps(ended))},
    )  # fmt: skip


def learn_numbers(resource: Resource, seen: dict[str, Any], scan: Scan) -> None:
    """The numbers of modules in folders that SHISO wrote itself, from the first scan that began
    after the write: learned, not a change."""
    written = resource.evidence.get(KEY)
    if not written or scan.started_at < datetime.fromisoformat(written["at"]):
        return
    counts = {e["path"]: e.get("module_count") for e in seen.get("addons") or []}
    for entry in resource.attributes.get("addons") or []:
        if entry.get("module_count") is None:
            entry["module_count"] = counts.get(entry["path"])


def _same_folders(old: Any, new: Any, current: str) -> bool:
    """The add-ons folders outside `current/`; a number of modules SHISO never saw is no change."""
    unseen = {e["path"] for e in old or [] if e.get("module_count") is None}

    def compared(entries: Any) -> list[dict[str, Any]]:
        return [
            {**e, "module_count": None} if e["path"] in unseen else e
            for e in entries or []
            if not e["path"].startswith(current)
        ]

    return compared(old) == compared(new)


def _same_duplicates(old: Any, new: Any, current: str) -> bool:
    """Which module stands in which folders outside `current/`, when in more than one. Which of
    them wins changes with a release."""

    def compared(entries: Any) -> list[tuple[str, list[str]]]:
        outside = [
            (e["module"], sorted(p for p in e["paths"] if not p.startswith(current)))
            for e in entries or []
        ]
        return sorted((module, paths) for module, paths in outside if len(paths) > 1)

    return compared(old) == compared(new)


def others_changes(changes: dict[str, Any], resource: Resource, scan: Scan) -> dict[str, Any]:
    """`changes` without what SHISO's own write explains."""
    written = resource.evidence.get(KEY)
    if not written:
        return changes
    at = parse_datetime(written["at"])
    assert at is not None
    if scan.started_at < at:  # it may have read the folders before the write
        return {k: change for k, change in changes.items() if k not in FOLDERS}
    if "addons_path" in changes:  # somebody changed the folders since
        return changes
    current = f"/opt/shiso/envs/{written['environment']}/current/"
    same = {"addons": _same_folders, "duplicates": _same_duplicates}
    return {
        k: change
        for k, change in changes.items()
        if k not in same or not same[k](change["from"], change["to"], current)
    }
