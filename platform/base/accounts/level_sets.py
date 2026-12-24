"""The levels each permission may take, its labels, help and headings: what the loaded modules
declare in their `security/<module>_permissions.xml` (decision 0167), the one source for role
edits, person overrides and their labels.

The tables are module attributes (`LEVELS`, `LEVEL_LABELS`, `LEVEL_HELP`, `GROUPS`,
`SHOWN_GROUPS`, `CAPABILITY_LABELS`, `CAPABILITY_HELP`, `GROUP_OF`, `READ_BY_FEATURES`), read from
`permission_files.catalogue()` each time, so a changed module list is seen at once.
`own` is left out because the matrix does not use it (owner item still open).
"""

from typing import Any

from base.accounts import permission_files

# The person page's first choice: no override, so the role's level applies.
SAME_CHOICE = {
    "value": "same",
    "label": "Same as role",
    "description": "Uses the level from this person's role.",
}

LEVELS: dict[str, frozenset[str]]  # only its type: the value comes from `__getattr__`


def __getattr__(name: str) -> Any:
    if name.startswith("__"):  # every import asks for `__path__`; `settings.py` imports this module
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    try:
        return permission_files.catalogue().tables[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None


def choices(
    capability: str, catalogue: permission_files.Catalogue | None = None
) -> list[tuple[str, str]]:
    """(level, label) pairs of a capability in the order the levels are declared."""
    catalogue = catalogue or permission_files.catalogue()
    allowed = catalogue.permissions[capability].levels
    return [(level, label) for level, label in catalogue.level_labels.items() if level in allowed]


def level_help(capability: str, level: str) -> str:
    """What `level` of `capability` gives, in words. "All" counts inside the access a person has,
    except for the permissions that say otherwise (`all_help`)."""
    catalogue = permission_files.catalogue()
    own = catalogue.permissions[capability].all_help if level == permission_files.ALL else ""
    return own or catalogue.level_help[level]


def enum_groups(
    catalogue: permission_files.Catalogue | None = None,
) -> dict[str, list[tuple[str, str]]]:
    """One API enum per distinct choice set (drf-spectacular names enums by their choices)."""
    catalogue = catalogue or permission_files.catalogue()
    groups: dict[frozenset[str], list[tuple[str, str]]] = {}
    for key, permission in catalogue.permissions.items():
        groups.setdefault(permission.levels, choices(key, catalogue))
    return {f"PermissionLevel{n}Enum": groups[key] for n, key in enumerate(groups, 1)}
