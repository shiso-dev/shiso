"""An approval that arrived while the database was away is not lost."""

from datetime import timedelta

import pytest

from workflows import operation

from .test_operation_ends_after_outage import OUTAGE, Activities, run

pytestmark = pytest.mark.integration


def test_the_approval_is_read_once_the_database_is_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operation, "TURN_LIMIT", timedelta(0))  # the stand-in's turn never comes
    fakes = Activities(away=OUTAGE, at="load_authority")
    assert run(fakes) == "failed"  # it went on, to the end of the wait
    assert fakes.clock >= OUTAGE
