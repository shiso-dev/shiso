"""An approval that arrived while the database was away is not lost."""

import pytest

from .test_operation_ends_after_outage import OUTAGE, Activities, run

pytestmark = pytest.mark.integration


def test_the_approval_is_read_once_the_database_is_back() -> None:
    fakes = Activities(away=OUTAGE, at="load_authority")
    assert run(fakes) == "failed"  # it goes on, to the stand-in's end
    assert fakes.clock >= OUTAGE
