"""The list sorts by the status word it shows: one that waits for its turn stands with the queued
ones, also over a page border."""

from itertools import groupby
from typing import Any

import pytest
from django.utils import timezone

from base.tests.authority_helpers import api_as
from base.tests.invitations_grants_helpers import make_admin
from fleet.operations.models import Operation

from .agents_helpers import make_operation

pytestmark = pytest.mark.django_db
S = Operation.State


def made(state: str, *, waits: bool = False) -> str:
    operation = make_operation()
    operation.state = state
    operation.turn_asked_at = timezone.now() if waits else None
    operation.save()
    return str(operation.pk)


def walk(api: Any, url: str, link: str) -> list[dict[str, Any]]:
    pages = []
    while url:
        found = api.get(url)
        assert found.status_code == 200
        pages.append(found.json())
        url = found.json()[link]
    return pages


@pytest.mark.parametrize("ordering", ["status", "-status"])
def test_one_that_waits_sorts_with_the_queued_over_a_page_border(ordering):
    queued, waiting, running = set(), set(), set()
    for _ in range(2):  # interleaved, so neither age nor state gives the order
        running.add(made(S.RUNNING))
        waiting.add(made(S.RUNNING, waits=True))
        queued.add(made(S.QUEUED))
    api = api_as(make_admin())
    first = f"/api/v1/models/operations.operation/?ordering={ordering}&page_size=3"

    pages = walk(api, first, "next")
    rows = [row for page in pages for row in page["results"]]
    words = [word for word, _ in groupby(row["status"] for row in rows)]
    assert words == sorted(["Queued", "Running"], reverse=ordering.startswith("-"))
    ids = [row["id"] for row in rows]
    assert len(ids) == len(set(ids)) == 6
    assert {row["id"] for row in rows if row["status"] == "Queued"} == queued | waiting

    back = walk(api, pages[-1]["previous"], "previous")
    assert [row["id"] for page in reversed(back) for row in page["results"]] == ids[:-3]


def test_a_saved_address_that_sorts_by_state_still_opens():
    made(S.QUEUED)
    api = api_as(make_admin())
    assert api.get("/api/v1/models/operations.operation/?ordering=-state").status_code == 200
