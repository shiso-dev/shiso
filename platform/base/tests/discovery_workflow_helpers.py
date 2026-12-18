"""Helpers moved out of test_discovery_workflow.py (MOD1 part 4b)."""

import json
from pathlib import Path
from typing import Any

from .a5_harness import make_worker
from .outbox_helpers import admin_and_client, workflow_ids

admin_and_client, workflow_ids, make_worker = admin_and_client, workflow_ids, make_worker


DATA = Path(__file__).resolve().parents[2] / "tests" / "data" / "discovery"


TYPES = ("systemd", "compose", "odoo_files", "edge")


def outputs(odoo_files: str = "odoo_files-mirrored") -> dict[str, dict[str, Any]]:
    def load(t: str) -> dict[str, Any]:
        name = odoo_files if t == "odoo_files" else t
        return dict(json.loads((DATA / f"debian-{name}.json").read_text()))

    return {f"discover.{t}": load(t) for t in TYPES}
