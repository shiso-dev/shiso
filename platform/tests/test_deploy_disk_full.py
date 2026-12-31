"""A check that ended because the server's disk is full says so."""

import pytest

from .deploy_check_helpers import World, failed

pytestmark = pytest.mark.django_db


def test_a_full_disk_is_named(monkeypatch):
    world = World(monkeypatch)
    world.check(**failed("the deploy job ended: disk_full"))
    found = world.readiness()
    assert any("disk of the server is full" in str(reason) for reason in found.reasons)
