"""SHISO's own change of an Odoo's add-ons folders is no drift: the finished job's writer tells
discovery what it wrote, and what lies below the environment's `current/` is SHISO's from then on.
A change by hand stays drift."""

import copy
from typing import Any

import pytest
from django.db import transaction

from base.tests.discovery_ingest_helpers import outputs
from discovery.ingest import ingest
from discovery.models import DriftProposal, Resource, Scan
from fleet.tests.agents_helpers import make_operation

from .discovery_adoption_helpers import Ctx, res
from .discovery_adoption_helpers import c as c

pytestmark = pytest.mark.django_db

UNIT = "odoo18.service"
ENTERPRISE, CORE, CUSTOM = "/opt/acme/enterprise", "/opt/acme/odoo/odoo/addons", "/opt/acme/custom"
BEFORE = [ENTERPRISE, CORE, CUSTOM]


def current(c: Ctx) -> str:
    return f"/opt/shiso/envs/{c.env_a.pk}/current/code"


@pytest.fixture
def adopted(c: Ctx) -> Ctx:
    for kind, name, body in (
        ("database", "acme_prod", {"environment": c.env_a.pk}),
        ("runtime", UNIT, None),
    ):
        done = c.post(c.admin_api, res(kind, name), "accept", body)
        assert done.status_code == 200, done.content
    return c


def seen(folders: list[str], counts: dict[str, int] | None = None, **fields: str) -> dict[str, Any]:
    """A scan of the server with these add-ons folders in the Odoo's configuration."""
    data = copy.deepcopy(outputs("debian", "odoo_files-mirrored"))
    config = data["discover.odoo_files"]["configs"]["items"][0]
    config["fields"] |= {"addons_path": folders, **fields}
    known = {entry["path"]: entry for entry in config["addons"]["items"]}
    config["addons"]["items"] = [
        {
            "path": folder,
            "status": "ok",
            "listing_truncated": False,
            "module_count": (counts or {}).get(
                folder, known.get(folder, {}).get("module_count", 4)
            ),
        }
        for folder in folders
    ]
    return data


def row(c: Ctx) -> Scan:
    return Scan.objects.create(operation=make_operation(), host=c.host)


def runtime() -> Resource:
    return res("runtime", UNIT)


def open_changes() -> list[dict[str, Any]]:
    proposals = runtime().proposals.filter(state=DriftProposal.State.OPEN).order_by("pk")
    return [p.changes for p in proposals]


def would_propose(c: Ctx, data: dict[str, Any]) -> set[str]:
    """What this scan would propose now; nothing of it stays."""
    with transaction.atomic():
        before = len(open_changes())
        ingest(row(c), data)
        found = {key for changes in open_changes()[before:] for key in changes}
        transaction.set_rollback(True)
    return found


def wrote(c: Ctx, folders: list[str]) -> None:
    from discovery import own_changes

    own_changes.record_addons_path(c.host.pk, UNIT, c.env_a.pk, folders)


def after(c: Ctx) -> list[str]:
    return [current(c), *BEFORE]


def test_the_page_shows_what_was_written(adopted):
    wrote(adopted, after(adopted))
    attributes = runtime().attributes
    assert attributes["addons_path"] == after(adopted)
    assert [entry["path"] for entry in attributes["addons"]] == after(adopted)
    assert open_changes() == []


def test_the_next_scan_proposes_nothing(adopted):
    ours = seen(after(adopted))
    assert "addons_path" in would_propose(adopted, ours)
    wrote(adopted, after(adopted))
    ingest(row(adopted), ours)
    assert open_changes() == []
    assert runtime().attributes["addons_path"] == after(adopted)


def test_a_scan_that_began_before_the_change_proposes_no_way_back(adopted):
    early = row(adopted)
    old = seen(BEFORE)
    wrote(adopted, after(adopted))
    ingest(early, old)
    assert open_changes() == []
    assert runtime().attributes["addons_path"] == after(adopted)


def test_an_early_scan_still_reports_what_shiso_did_not_write(adopted):
    early = row(adopted)
    wrote(adopted, after(adopted))
    ingest(early, seen(BEFORE, data_dir="/srv/elsewhere"))
    assert [set(changes) for changes in open_changes()] == [{"data_dir"}]


def test_the_second_release_is_no_drift(adopted):
    """The folders stay, the link leads elsewhere: other modules and duplicates below `current/`."""
    wrote(adopted, after(adopted))
    ingest(row(adopted), seen(after(adopted)))
    second = seen(after(adopted), counts={current(adopted): 9})
    config = second["discover.odoo_files"]["configs"]["items"][0]
    config["duplicates"]["items"].append(
        {
            "module": "sale_extra",
            "paths": [current(adopted), CUSTOM],
            "shadowed": [CUSTOM],
            "winner": current(adopted),
        }  # fmt: skip
    )
    ingest(row(adopted), second)
    assert open_changes() == []


def test_a_folder_of_its_own_that_changed_is_still_drift(adopted):
    wrote(adopted, after(adopted))
    ingest(row(adopted), seen(after(adopted), counts={CUSTOM: 7}))
    assert [set(changes) for changes in open_changes()] == [{"addons"}]


@pytest.mark.parametrize("edit", ["back", "added", "another-environment"])
def test_a_change_by_hand_afterwards_is_drift(adopted, edit):
    wrote(adopted, after(adopted))
    folders = {
        "back": BEFORE,
        "added": [*after(adopted), "/srv/by-hand"],
        "another-environment": [
            f"/opt/shiso/envs/{adopted.env_b.pk}/current/code",
            *after(adopted),
        ],
    }[edit]
    ingest(row(adopted), seen(folders))
    assert any(changes.get("addons_path", {}).get("to") == folders for changes in open_changes())


def test_open_proposals_about_what_was_written_are_closed(adopted):
    ingest(row(adopted), seen(after(adopted), data_dir="/srv/elsewhere"))
    ingest(row(adopted), seen(after(adopted)))  # the folders alone, seen halfway through a deploy
    assert any("addons_path" in changes for changes in open_changes())
    wrote(adopted, after(adopted))
    assert not any(set(changes) <= {"addons_path", "addons"} for changes in open_changes())
