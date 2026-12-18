"""Operations sort newest first, so a server's Operations tab shows the 5 newest (audit FL-02)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.operations_helpers import env_target
from fleet.operations.api import OPERATION_API
from fleet.operations.models import Operation

from .operations_helpers import create

pytestmark = pytest.mark.django_db


def test_the_default_ordering_is_newest_first_with_the_id_as_tie_break():
    assert OPERATION_API.ordering == ("-created_at", "-id")


def test_the_list_returns_the_five_newest_in_order(world):  # noqa: F811
    admin = make_admin()
    now = timezone.now()
    for i in range(8):
        op = create(admin, [env_target(world.envs["A1-stg"])], f"k{i}")
        Operation.objects.filter(pk=op.pk).update(created_at=now - timedelta(minutes=8 - i))
    newest = [
        str(pk) for pk in Operation.objects.order_by("-created_at").values_list("pk", flat=True)[:5]
    ]
    page = api_as(admin).get("/api/v1/models/operations.operation/", {"page_size": 5}).json()
    assert [row["id"] for row in page["results"]] == newest
