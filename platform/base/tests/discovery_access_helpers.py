"""Helpers moved out of test_discovery_access.py (MOD1 part 4b)."""

from base.accounts.models import RoleCapability


def set_developer_level(level: str) -> None:
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level=level
    )  # what an administrator does to the row; no API edits it yet
