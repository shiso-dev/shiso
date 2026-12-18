"""MOD2 storage removed: `ModelAPI.storage` is gone (a screen that is not a model names its
proxy model, `discovery.Candidate`, like invitations and service accounts do).

(a) `ModelAPI` has no `storage`. (b) The Discovery screen API (the list, its groups, its filters,
what each of the eight people is answered) equals the snapshot taken before the change
(`SHISO_WRITE_SNAPSHOT=1` rewrites it).
"""

import dataclasses
import json
import os
import re
from typing import Any

import pytest

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as
from base.tests.tenancy_snapshot import dump
from base.view_engine.model_api import ModelAPI
from discovery.models import Resource
from fleet.tests.agents_helpers import make_host

from .discovery_access_helpers import seed_resource
from .discovery_snapshot import DATA, load, people

SNAPSHOT = DATA / "discovery_storage.json"
LIST = "/api/v1/models/discovery.candidate/"
QUERIES = (
    "",
    "?group_by=kind",
    "?group_by=host",
    "?kind=runtime",
    "?search=database",
    "?ordering=-first_seen",
)


def test_model_api_has_no_storage_field():
    assert "storage" not in {f.name for f in dataclasses.fields(ModelAPI)}


def scrub(text: str) -> str:
    """Ids and times are not part of the answer."""
    text = re.sub(r"(/[a-z]+/|=)\d+", r"\1N", text)
    text = re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+Z", "TIME", text)
    return re.sub(
        r'"(id|host|host_id|environment_id|resource|key|scan|project|environment|value)": (\d+)',
        r'"\1": 0',
        text,
    )


def answers(world: Any) -> dict[str, Any]:  # noqa: F811
    one, two = make_host("storage-1"), make_host("storage-2")
    for host, name, kind, env in (
        (one, "loose-runtime", "runtime", None),
        (one, "loose-database", "database", None),
        (one, "loose-server", "postgres_server", None),
        (two, "loose-filestore", "filestore", None),
        (two, "in-a", "runtime", world.envs["A1-stg"]),
        (two, "in-b", "database", world.envs["B1-stg"]),
    ):
        resource = seed_resource(host, name, env)
        Resource.objects.filter(pk=resource.pk).update(kind=kind, state=Resource.State.CANDIDATE)
    result: dict[str, Any] = {}
    for name, user in people(world).items():
        api = api_as(user)
        out: dict[str, Any] = {}
        for query in QUERIES:
            response = api.get(LIST + query)
            body = response.json() if response.status_code == 200 else {}
            out[query] = json.loads(scrub(json.dumps({"status": response.status_code, **body})))
        result[name] = out
    return result


@pytest.mark.django_db
def test_the_discovery_screen_api_equals_the_snapshot(world):  # noqa: F811
    taken = answers(world)
    if os.environ.get("SHISO_WRITE_SNAPSHOT"):
        SNAPSHOT.write_text(dump(taken), encoding="utf-8")
        return
    assert dump(taken) == dump(load(SNAPSHOT))
