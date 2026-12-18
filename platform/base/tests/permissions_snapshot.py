"""What the permission screens and API answer, as stable JSON (MOD3 part 1, decision 0167)."""

import json
from pathlib import Path
from typing import Any

from base.accounts import level_sets, role_levels

FILE = Path(__file__).parent / "data" / "permissions_snapshot.json"


def tables() -> dict[str, Any]:
    return {
        "LEVELS": {k: sorted(v) for k, v in role_levels.LEVELS.items()},
        "LEVEL_LABELS": role_levels.LEVEL_LABELS,
        "CAPABILITY_LABELS": level_sets.CAPABILITY_LABELS,
        "GROUP_OF": level_sets.GROUP_OF,
        "CAPABILITY_HELP": level_sets.CAPABILITY_HELP,
        "LEVEL_HELP": level_sets.LEVEL_HELP,
        "GROUPS": {g: list(caps) for g, caps in level_sets.GROUPS.items()},
        "SHOWN": sorted(level_sets.READ_BY_FEATURES),
        "choices": {c: level_sets.choices(c) for c in role_levels.LEVELS},
        "enums": level_sets.enum_groups(),
    }


def unkeyed(value: Any) -> Any:
    """Row numbers depend on how many rows other tests made; drop them."""
    if isinstance(value, dict):
        return {k: unkeyed(v) for k, v in value.items() if k not in ("id", "grant")}
    return [unkeyed(v) for v in value] if isinstance(value, list) else value


def payloads(api: Any, person: Any) -> dict[str, Any]:
    roles = api.get("/api/v1/models/accounts.role/").json()["results"]
    result: dict[str, Any] = unkeyed(
        {
            "roles": {
                r["key"]: api.get(f"/api/v1/models/accounts.role/{r['id']}").json() for r in roles
            },
            "person": api.get(f"/api/v1/models/accounts.user/{person.pk}").json()["permissions"],
        }
    )
    return result


def dump(value: Any) -> str:
    return json.dumps(value, indent=1, sort_keys=True) + "\n"
