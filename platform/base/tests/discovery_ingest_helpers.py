"""Helpers moved out of test_discovery_ingest.py (MOD1 part 4b)."""

import json
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parents[2] / "tests" / "data" / "discovery"


TYPES = ("systemd", "compose", "odoo_files", "edge")


def outputs(os_: str, odoo_files: str = "odoo_files") -> dict[str, dict[str, Any]]:
    def load(t: str) -> dict[str, Any]:
        name = odoo_files if t == "odoo_files" else t
        return dict(json.loads((DATA / f"{os_}-{name}.json").read_text()))

    return {f"discover.{t}": load(t) for t in TYPES}
