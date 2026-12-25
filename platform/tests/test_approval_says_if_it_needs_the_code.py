"""The operation says whether approving it asks for the two-step code (`needs_code`), and it says so
exactly when approving without one is refused for it."""

import pytest

from base.tenancy.models import Environment

from .shared_plan_helpers import Shared, change, read

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(monkeypatch) -> Shared:
    return Shared(monkeypatch)


# environment, shared, action can be exempt, expected
WAITING = {
    "production": ("prod", False, True, True),
    "production_always_approved": ("prod", False, False, True),
    "shared_development": ("dev", True, True, True),
    "shared_development_always_approved": ("dev", True, False, True),
    "own_staging_always_approved": ("stg", False, False, False),
}


@pytest.mark.parametrize("case", WAITING)
def test_needs_code_says_what_approving_will_ask(world, case):
    kind, shared, exempt, expected = WAITING[case]
    env = getattr(world, kind)
    world.action(non_production_exempt=exempt)
    world.box = [change(env, *([world.other] if shared else []))]
    operation = world.create(env)
    assert read(world.boss, operation).get("needs_code") is expected
    response = world.approve(world.boss, operation, code=False)
    assert response.status_code == (400 if expected else 200), response.content


def test_the_own_development_service_asks_for_no_code(world):
    world.action()
    world.box = [change(world.dev)]
    assert read(world.boss, world.create(world.dev)).get("needs_code") is False


def test_a_waiting_change_whose_environment_is_no_longer_production_still_asks(world):
    world.action()
    world.box = [change(world.prod)]
    operation = world.create(world.prod)
    Environment.objects.filter(pk=world.prod.pk).update(kind="development")
    assert read(world.boss, operation).get("needs_code") is True
    assert "code" in world.approve(world.boss, operation, code=False).json()
