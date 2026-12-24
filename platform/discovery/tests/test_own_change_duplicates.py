"""A module that stood in two folders of its own before a deploy also stands in the release: that
is SHISO's doing, no drift. A new folder for it is."""

from typing import Any

import pytest

from discovery.ingest import ingest
from discovery.models import Resource

from .discovery_adoption_helpers import Ctx
from .discovery_adoption_helpers import c as c
from .test_own_config_change import (
    CUSTOM,
    ENTERPRISE,
    after,
    current,
    open_changes,
    row,
    seen,
    wrote,
)
from .test_own_config_change import adopted as adopted

pytestmark = pytest.mark.django_db


def with_duplicate(folders: list[str], paths: list[str]) -> dict[str, Any]:
    data = seen(folders)
    config = data["discover.odoo_files"]["configs"]["items"][0]
    found = {"module": "sale_extra", "paths": paths, "shadowed": paths[1:], "winner": paths[0]}
    config["duplicates"]["items"] = [found]
    return data


def test_a_duplicate_that_the_release_holds_too_is_no_drift(adopted: Ctx) -> None:
    twice = [CUSTOM, ENTERPRISE]
    runtime = Resource.objects.get(kind="runtime", name="odoo18.service")
    found = with_duplicate([ENTERPRISE, CUSTOM], twice)["discover.odoo_files"]["configs"]["items"]
    runtime.attributes = {**runtime.attributes, "duplicates": found[0]["duplicates"]["items"]}
    runtime.save(update_fields=["attributes"])  # as it was adopted
    wrote(adopted, after(adopted))
    ingest(row(adopted), with_duplicate(after(adopted), [current(adopted), *twice]))
    assert open_changes() == []
