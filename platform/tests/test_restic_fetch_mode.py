"""A program that SHISO keeps can be run by SHISO, and only its owner can change it."""

import pytest

from fleet.agents import tools
from tests.test_restic_fetch import NAMES, Publisher, publisher  # noqa: F401  # fixture

pytestmark = pytest.mark.django_db


def test_a_kept_program_can_be_run_and_gets_its_mode_back(publisher: Publisher) -> None:  # noqa: F811
    assert tools.fetch() == ""
    path = tools.kept(NAMES[0])
    assert path is not None and path.stat().st_mode & 0o777 == 0o755
    path.chmod(0o644)
    assert tools.kept(NAMES[0]) == path
    assert path.stat().st_mode & 0o777 == 0o755
