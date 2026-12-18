"""Every registered list has a stable default order: it starts with a meaningful field and ends in
a unique one, so pages never shuffle (audit FL-02)."""

import pytest
from django.apps import apps

from base.view_engine import model_api


def all_apis() -> list[model_api.ModelAPI]:
    model_api.generic_routes()  # imports the declaring modules, filling VIEWSETS and STANDALONE
    views = [*model_api.VIEWSETS.values(), *model_api.STANDALONE]
    found = {v.api.model: v.api for v in views if getattr(v, "api", None) is not None}
    return list(found.values())


def test_the_registry_is_not_empty():
    assert len(all_apis()) >= 10


@pytest.mark.parametrize("api", all_apis(), ids=lambda a: a.model)
def test_the_default_ordering_ends_in_a_unique_field(api):
    assert api.ordering, "no default ordering: the database may return rows in any order"
    last = api.ordering[-1].lstrip("-")
    model = apps.get_model(api.model)
    field = model._meta.pk if last == "pk" else model._meta.get_field(last)
    assert field.unique or field.primary_key, f"{api.model} ends in {last!r}, which can repeat"


@pytest.mark.parametrize("api", all_apis(), ids=lambda a: a.model)
def test_the_default_ordering_does_not_start_with_a_random_primary_key(api):
    first = api.ordering[0].lstrip("-")
    model = apps.get_model(api.model)
    field = model._meta.pk if first == "pk" else model._meta.get_field(first)
    assert not (field.primary_key and field.get_internal_type() == "UUIDField"), (
        f"{api.model} starts with a UUID key: its order is random"
    )
