"""A `@pytest.mark.quarantine` test runs, but its failure does not fail the run.

For a flaky test that is being fixed: scripts/flaky-tally.py still lists its failures.
"""

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if item.get_closest_marker("quarantine"):
            item.add_marker(pytest.mark.xfail(reason="quarantine", strict=False))
