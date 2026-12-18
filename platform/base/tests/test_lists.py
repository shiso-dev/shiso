"""U3a Phase A: exercise the shared mechanism independently of product list wiring."""

from base64 import b64encode
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.accounts.list_views import ListAPIView
from base.accounts.lists import ListOrderingFilter, ListPagination, ListSearchFilter
from base.tenancy.api import ProjectSerializer
from base.tenancy.models import Client, Project

pytestmark = pytest.mark.django_db


def request(params: dict[str, Any] | None = None) -> Request:
    return Request(APIRequestFactory().get("/api/v1/models/tenancy.project/", params or {}))


def token(value: str) -> str:
    return b64encode(value.encode()).decode()


def page(qs: Any, params: dict[str, Any] | None = None, view: Any = None) -> Any:
    req = request(params)
    view = view or SimpleNamespace(ordering=("pk",), ordering_fields=("id", "pk", "name"))
    filtered = ListSearchFilter().filter_queryset(req, qs, view)
    paginator = ListPagination()
    rows = paginator.paginate_queryset(filtered, req, view)
    assert rows is not None
    return paginator.get_paginated_response([row.pk for row in rows]).data


def follow(qs: Any, url: str, view: Any = None) -> Any:
    params = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
    return page(qs, params, view)


@pytest.fixture
def projects(db):
    client = Client.objects.create(name="In scope", slug="in")
    Project.objects.bulk_create(
        [Project(client=client, name=f"Project {i:03}") for i in range(105)]
    )
    other = Client.objects.create(name="Outside", slug="outside")
    Project.objects.create(client=other, name="Secret")
    return Project.objects.filter(client=client)


def test_envelope_defaults_and_forward_backward(projects, django_assert_num_queries):
    with django_assert_num_queries(2):
        first = page(projects)
    ids = list(projects.order_by("pk").values_list("pk", flat=True))
    assert set(first) == {"count", "next", "previous", "results"}
    assert first["count"] == 105
    assert first["results"] == ids[:25]
    assert first["previous"] is None
    second = follow(projects, first["next"])
    assert second["count"] == 105
    assert second["results"] == ids[25:50]
    assert follow(projects, second["previous"]) == first
    last = follow(projects, follow(projects, follow(projects, second["next"])["next"])["next"])
    assert last["results"] == ids[100:]
    assert last["next"] is None


@pytest.mark.parametrize("size", [1, 25, 50, 100])
def test_valid_sizes_and_fixed_page_queries(projects, size, django_assert_num_queries):
    with django_assert_num_queries(2):
        result = page(projects, {"page_size": size})
    assert result["count"] == 105
    assert len(result["results"]) == size


@pytest.mark.parametrize("value", ["", "0", "-1", "101", "abc", "1.5"])
def test_invalid_page_size(value):
    with pytest.raises(ValidationError) as error:
        ListPagination().get_page_size(request({"page_size": value}))
    assert "page_size" in error.value.detail


@pytest.mark.parametrize(
    "value",
    [
        "",
        "garbage",
        "!!!!",
        "é",
        token("x=1"),
        token("o=-1"),
        token("o=1001"),
        token("r=2"),
        token("o=1&o=2"),
        token("p=1&p=2"),
        token("o=x"),
    ],
)
def test_malformed_cursor(value):
    with pytest.raises(ValidationError) as error:
        ListPagination().decode_cursor(request({"cursor": value}))
    assert "cursor" in error.value.detail


@pytest.mark.parametrize("ordering", ["pk", "-id", "created_at", "-created_at"])
def test_malformed_typed_position(projects, ordering):
    view = SimpleNamespace(ordering=(ordering,), ordering_fields=("pk", "id", "created_at"))
    qs = Client.objects.all() if "created_at" in ordering else projects
    with pytest.raises(ValidationError) as error:
        page(qs, {"cursor": token("p=invalid")}, view)
    assert "cursor" in error.value.detail


@pytest.mark.parametrize("value", ["", "unknown", "name,secret", "name,", "--name", "?"])
def test_invalid_ordering(projects, value):
    with pytest.raises(ValidationError) as error:
        page(projects, {"ordering": value})
    assert "ordering" in error.value.detail


@pytest.mark.parametrize(
    "value,expected",
    [
        ("name", ("name", "pk")),
        ("-name", ("-name", "pk")),
        ("name,-id", ("name", "-id")),
        ("id,name", ("id",)),
    ],
)
def test_ordering_ends_in_primary_key(projects, value, expected):
    view = SimpleNamespace(ordering_fields=("id", "name"))
    assert (
        ListOrderingFilter().get_ordering(request({"ordering": value}), projects, view) == expected
    )


def test_filters_and_search_narrow_scope_and_count(projects):
    view = SimpleNamespace(filter_params={"client": "client_id"}, search_fields=("name",))
    assert page(projects, {"search": "Secret"}, view)["count"] == 0
    assert page(projects, {"client": Client.objects.get(slug="outside").pk}, view)["count"] == 0
    result = page(projects, {"search": '"Project 010"'}, view)
    assert result["results"] == [projects.get(name="Project 010").pk]
    assert result["count"] == 1
    unknown = page(projects, {"unknown": "Secret"}, view)
    assert unknown["results"] == page(projects, view=view)["results"]
    assert unknown["count"] == 105
    with pytest.raises(ValidationError) as error:
        page(projects, {"client": "invalid"}, view)
    assert "client" in error.value.detail


def test_empty_page(projects):
    assert page(projects.none()) == {"count": 0, "next": None, "previous": None, "results": []}


def test_cursor_stable_after_insert(projects):
    view = SimpleNamespace(ordering=("-pk",), ordering_fields=("pk",))
    ids = list(projects.order_by("-pk").values_list("pk", flat=True))
    first = page(projects, view=view)
    Project.objects.create(client=projects.first().client, name="Inserted")
    second = follow(projects, first["next"], view)
    assert second["results"] == ids[25:50]
    assert second["count"] == 106


def test_tied_positions_use_deterministic_key(projects):
    view = SimpleNamespace(ordering=("client_id",), ordering_fields=("client_id",))
    first = page(projects, view=view)
    second = follow(projects, first["next"], view)
    assert first["results"] + second["results"] == list(
        projects.order_by("pk").values_list("pk", flat=True)[:50]
    )
    assert follow(projects, second["previous"], view) == first


@pytest.mark.parametrize("ordering", [("name",), ("-name",), ("name", "-client_id")])
def test_forward_and_backward_across_tie_boundaries(projects, ordering):
    view = SimpleNamespace(ordering=ordering, ordering_fields=("name", "client_id"))
    # Equal project names are permitted across clients, so exercise several tie sizes.
    clients = [Client.objects.create(name=f"Client {i}", slug=f"c{i}") for i in range(60)]
    Project.objects.bulk_create(
        [
            Project(client=client, name=name)
            for name in ("Alpha", "Beta", "Gamma")
            for client in clients
        ]
    )
    qs = Project.objects.filter(client__in=clients)
    ids = list(qs.order_by(*ordering, "pk").values_list("pk", flat=True))
    pages = [page(qs, view=view)]
    while pages[-1]["next"]:
        pages.append(follow(qs, pages[-1]["next"], view))
    assert [pk for result in pages for pk in result["results"]] == ids
    for current, previous in zip(pages[1:], pages, strict=False):
        assert follow(qs, current["previous"], view)["results"] == previous["results"]
    current = pages[-1]
    for previous in reversed(pages[:-1]):
        current = follow(qs, current["previous"], view)
        assert current["results"] == previous["results"]


def test_non_key_ordering_has_fixed_query_budget(projects, django_assert_num_queries):
    view = SimpleNamespace(ordering=("name",))
    for size in (1, 100):
        with django_assert_num_queries(4):
            result = page(projects, {"page_size": size}, view)
        assert len(result["results"]) == size


def test_api_view_uses_same_list_path_and_serializer_context(projects):
    class ProjectsView(ListAPIView):
        permission_classes = []
        authentication_classes = []
        serializer_class = ProjectSerializer
        ordering_fields = ("name",)
        search_fields = ("name",)

        def get_queryset(self):
            return projects

    response = ProjectsView.as_view()(APIRequestFactory().get("/", {"search": "Project 010"}))
    assert response.status_code == 200
    assert response.data["count"] == 1
    assert response.data["results"][0]["name"] == "Project 010"
    bad = ProjectsView.as_view()(APIRequestFactory().get("/", {"ordering": "secret"}))
    assert bad.status_code == 400
    assert "ordering" in bad.data


def test_schema_matches_runtime_envelope():
    paginator = ListPagination()
    schema = paginator.get_paginated_response_schema({"type": "array", "items": {"type": "object"}})
    assert set(schema["required"]) == {"count", "next", "previous", "results"}
    assert schema["properties"]["count"] == {"type": "integer", "minimum": 0}
    parameters = {p["name"]: p for p in paginator.get_schema_operation_parameters(None)}
    assert set(parameters) == {"cursor", "page_size"}
    assert parameters["page_size"]["schema"] == {
        "type": "integer",
        "minimum": 1,
        "maximum": 100,
        "default": 25,
    }
