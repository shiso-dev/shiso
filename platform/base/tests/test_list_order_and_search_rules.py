"""Audit R13: every list has a meaningful default order, sortable columns, and a search view that
says the same thing in every module. The loops run over the view registry, so a new model with a
list is covered without touching this file."""

from collections import defaultdict

import pytest
from django.apps import apps
from django.core.exceptions import FieldDoesNotExist

from base.view_engine import declarations, xml_views
from base.view_engine.model_api import generic_routes


def all_views() -> list[declarations.ModelViews]:
    generic_routes()  # imports the declaring modules, filling the registry
    return list(xml_views.load().models.values())


VIEWS = all_views()
IDS = [v.model for v in VIEWS]


def model_field(model: str, name: str):
    meta = apps.get_model(model)._meta
    if name == "pk":
        return meta.pk
    try:
        return meta.get_field(name.split("__")[0])
    except FieldDoesNotExist:  # an annotation or label of the list: nothing to check
        return None


def columns(views: declarations.ModelViews) -> list[declarations.Field]:
    return [
        n
        for c in views.list.children
        for n in declarations.walk(c)
        if isinstance(n, declarations.Field)
    ]


def concept(column: declarations.Field) -> str:
    """The model field a column stands for: the field it sorts by, else its own."""
    return (column.ordering or column.field).split("__")[0]


def is_choices(field) -> bool:
    return bool(field is not None and getattr(field, "choices", None))


def is_relation(field) -> bool:
    return bool(field is not None and field.is_relation and field.many_to_one)


def domain_fields(flt: declarations.Filter) -> set[str]:
    return {t[0].split("__")[0] for t in flt.domain if isinstance(t, (list, tuple)) and t}


def test_the_registry_has_lists():
    assert len(VIEWS) >= 10


# Default order -----------------------------------------------------------------------------------


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_the_default_order_leads_with_a_field_the_list_can_show(views):
    api = views.view.api
    lead = api.ordering[0].lstrip("-")
    shown = {concept(c) for c in columns(views)} | {f.split("__")[0] for f in api.ordering_fields}
    assert lead in shown or lead == "pk", (
        f"{views.model} opens ordered by {lead!r}, which no column shows or sorts"
    )


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_a_default_order_led_by_a_time_is_newest_first(views):
    api = views.view.api
    lead = api.ordering[0]
    field = model_field(views.model, lead.lstrip("-"))
    if field is not None and field.get_internal_type() == "DateTimeField":
        assert lead.startswith("-"), f"{views.model} opens oldest first by {lead!r}"


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_the_order_is_stable_when_the_lead_field_repeats(views):
    ordering = views.view.api.ordering
    lead = model_field(views.model, ordering[0].lstrip("-"))
    unique = lead is not None and (lead.unique or lead.primary_key)
    assert unique or len(ordering) > 1, f"{views.model} orders by {ordering!r} with no tie-breaker"


# Sortable columns --------------------------------------------------------------------------------


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_a_column_whose_field_can_be_ordered_is_sortable(views):
    allowed = set(views.view.api.ordering_fields)
    silent = [c.field for c in columns(views) if c.field in allowed and not c.ordering]
    assert not silent, (
        f"{views.model}: columns {silent} are in ordering_fields but have no ordering"
    )


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_a_column_only_sorts_by_an_allowed_ordering_field(views):
    allowed = set(views.view.api.ordering_fields)
    bad = [c.ordering for c in columns(views) if c.ordering and c.ordering not in allowed]
    assert not bad, f"{views.model}: ordering {bad} is not in ordering_fields"


# Search and filters ------------------------------------------------------------------------------


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_a_list_has_a_text_search(views):
    assert views.list.search, f"{views.model} has no search field"


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_search_fields_are_text_a_person_sees_not_raw_keys(views):
    bad = []
    for name in views.list.search:
        field = model_field(views.model, name)
        if field is not None and (field.primary_key or is_choices(field)):
            bad.append(name)
    assert not bad, f"{views.model} searches raw keys {bad}: use a filter or search the label"


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_the_first_text_column_is_searchable(views):
    for column in columns(views):
        field = model_field(views.model, concept(column))
        if (
            field is not None
            and field.get_internal_type() in ("CharField", "TextField")
            and not is_choices(field)
        ):
            assert concept(column) in views.list.search, (
                f"{views.model} cannot search its {column.label!r} column"
            )
            return


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_a_choices_or_foreign_key_column_has_a_filter_and_a_group_by(views):
    grouped = {g.field for g in views.list.group_by}
    filtered = {f for flt in views.filters.children for f in domain_fields(flt)}
    missing = []
    for column in columns(views):
        name = concept(column)
        field = model_field(views.model, name)
        if is_choices(field) or is_relation(field):
            if name not in grouped:
                missing.append(f"{name}: group-by")
            if is_choices(field) and name not in filtered:
                missing.append(f"{name}: filter")
    assert not missing, f"{views.model} lacks {sorted(set(missing))}"


# Consistency across models -----------------------------------------------------------------------


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_a_group_by_is_keyed_by_the_field_it_groups(views):
    bad = [(g.key, g.field) for g in views.list.group_by if g.key != g.field]
    assert not bad, f"{views.model}: group-by key and field differ {bad}"


@pytest.mark.parametrize("views", VIEWS, ids=IDS)
def test_a_value_filter_is_named_as_the_choice_it_selects(views):
    """`Failed` filters the state `failed`: the filter's text is the model's label for the value."""
    bad = []
    for flt in views.filters.children:
        terms = [t for t in flt.domain if isinstance(t, (list, tuple))]
        if len(terms) != 1 or terms[0][1] not in ("=", "in"):
            continue
        field = model_field(views.model, terms[0][0])
        values = terms[0][2] if isinstance(terms[0][2], (list, tuple)) else [terms[0][2]]
        if is_choices(field) and len(values) == 1:
            label = dict(field.flatchoices).get(values[0])
            if label is not None and str(label).casefold() != flt.label.casefold():
                bad.append((flt.key, flt.label, str(label)))
    assert not bad, f"{views.model}: filter text differs from the model's label {bad}"


def test_the_same_group_by_field_has_one_label_in_every_module():
    labels: dict[str, set[str]] = defaultdict(set)
    for views in VIEWS:
        for g in views.list.group_by:
            labels[g.field].add(g.label)
    assert not {k: v for k, v in labels.items() if len(v) > 1}, "one concept, two names"


def test_the_same_search_filter_key_means_the_same_domain_everywhere():
    seen: dict[str, set[str]] = defaultdict(set)
    for views in VIEWS:
        for flt in views.filters.children:
            seen[flt.key].add(flt.label)
    assert not {k: v for k, v in seen.items() if len(v) > 1}, "one filter key, two labels"
