"""A repository that SHISO could not read for a day stands on the Attention page, for whoever sees
its project."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source.models import Repository
from source.tests.checking_helpers import working
from source.tests.repository_helpers import api_of, names  # noqa: F401

pytestmark = pytest.mark.django_db


def lines(api: Any) -> list[str]:
    found = api.get("/api/v1/attention")
    assert found.status_code == 200, found.content
    return [r["route"] for r in found.json()["results"] if r["kind"] == "silent_repository"]


def test_one_line_for_each_silent_repository_of_the_own_clients(world: Any, names: Any) -> None:  # noqa: F811
    ensure_roles()
    mine, theirs, fresh = (working(project) for project in (world.a1, world.b1, world.a2))
    boss, ann = api_of("boss"), api_of("ann", "developer", client=world.a)
    assert lines(boss) == []  # they never worked: whoever adds them is still busy with it
    long_ago = timezone.now() - timedelta(hours=25)
    Repository.objects.filter(pk__in=[mine.pk, theirs.pk]).update(reached_at=long_ago)
    Repository.objects.filter(pk=fresh.pk).update(reached_at=timezone.now() - timedelta(hours=23))
    assert sorted(lines(boss)) == sorted(f"/repositories/{one.pk}" for one in (mine, theirs))
    assert lines(ann) == [f"/repositories/{mine.pk}"]
