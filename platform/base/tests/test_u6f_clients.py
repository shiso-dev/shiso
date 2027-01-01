"""U6f: the client's contact details and the people at the client (decision 0134)."""

import json

import pytest
from rest_framework.test import APIClient

from base.accounts.models import Grant, Role
from base.audit.models import AuditEvent
from base.tenancy.models import Client, ClientContact

from .authority_helpers import api_as, make_user  # noqa: F401
from .authority_helpers import users as users
from .authority_helpers import world as world
from .invitations_grants_helpers import make_admin

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin_api() -> APIClient:
    return api_as(make_admin("u6f-admin"))


def people(*pairs: tuple[str, str, str]) -> list[dict[str, str]]:
    return [{"name": n, "email": e, "role": r} for n, e, r in pairs]


def test_the_client_has_the_odoo_partner_contact_fields(admin_api):
    body = admin_api.post(
        "/api/v1/models/tenancy.client/",
        {
            "name": "Acme", "slug": "acme", "street": "1 Main Rd", "street2": "Floor 2",
            "city": "Karachi", "state": "Sindh", "postal_code": "74000", "country": "Pakistan",
            "phone": "+92 21 111", "email": "hello@acme.test", "website": "https://acme.test",
            "tax_id": "NTN-123",
        },
        format="json",
    )  # fmt: skip
    assert body.status_code == 201, body.content
    row = Client.objects.get(slug="acme")
    assert (row.street, row.postal_code, row.tax_id) == ("1 Main Rd", "74000", "NTN-123")


@pytest.mark.parametrize(
    ("field", "value"),
    [("email", "not-an-email"), ("website", "acme dot com")],
)
def test_a_bad_email_or_website_is_a_field_error(admin_api, field, value):
    response = admin_api.post(
        "/api/v1/models/tenancy.client/",
        {"name": "Bad", "slug": "bad", field: value},
        format="json",
    )
    assert response.status_code == 400
    assert list(response.json()) == [field]


def test_people_are_added_edited_and_removed_in_one_save(admin_api, world):
    url = f"/api/v1/models/tenancy.client/{world.a.pk}"
    keep = ClientContact.objects.create(client=world.a, name="Keep", email="keep@x.test")
    drop = ClientContact.objects.create(client=world.a, name="Drop", email="drop@x.test")
    body = admin_api.patch(
        url,
        {
            "phone": "123",
            "contacts": [
                {"id": keep.pk, "name": "Kept", "email": "keep@x.test", "role": "CFO"},
                {"name": "New", "email": "new@x.test", "role": ""},
            ],
        },
        format="json",
    )
    assert body.status_code == 200, body.content
    rows = {c.email: c for c in ClientContact.objects.filter(client=world.a)}
    assert set(rows) == {"keep@x.test", "new@x.test"}
    assert (rows["keep@x.test"].pk, rows["keep@x.test"].name, rows["keep@x.test"].role) == (
        keep.pk, "Kept", "CFO",
    )  # fmt: skip
    assert not ClientContact.objects.filter(pk=drop.pk).exists()
    assert [c["email"] for c in body.json()["contacts"]] == ["keep@x.test", "new@x.test"]
    assert admin_api.get(url).json()["phone"] == "123"


def test_a_save_without_contacts_leaves_the_people_alone(admin_api, world):
    ClientContact.objects.create(client=world.a, name="Stay", email="stay@x.test")
    assert (
        admin_api.patch(
            f"/api/v1/models/tenancy.client/{world.a.pk}", {"phone": "1"}, format="json"
        ).status_code
        == 200
    )
    assert ClientContact.objects.filter(client=world.a).count() == 1


def test_a_duplicate_email_is_an_error_on_that_line_and_nothing_is_saved(admin_api, world):
    ClientContact.objects.create(client=world.a, name="Old", email="old@x.test")
    response = admin_api.patch(
        f"/api/v1/models/tenancy.client/{world.a.pk}",
        {
            "phone": "999",
            "contacts": people(("One", "same@x.test", ""), ("Two", "SAME@x.test", "")),
        },
        format="json",
    )
    assert response.status_code == 400
    errors = response.json()["contacts"]
    assert errors[0] == {} and "email" in errors[1]
    world.a.refresh_from_db()
    assert world.a.phone == "" and ClientContact.objects.get(client=world.a).email == "old@x.test"


def test_a_line_cannot_take_over_another_clients_person(admin_api, world):
    other = ClientContact.objects.create(client=world.b, name="B person", email="b@x.test")
    response = admin_api.patch(
        f"/api/v1/models/tenancy.client/{world.a.pk}",
        {"contacts": [{"id": other.pk, "name": "Taken", "email": "b@x.test", "role": ""}]},
        format="json",
    )
    assert response.status_code == 400
    other.refresh_from_db()
    assert (other.client_id, other.name) == (world.b.pk, "B person")


@pytest.mark.parametrize("who", ["client_a", "project_a1", "env_a1_stg"])
def test_a_non_administrator_write_is_refused_even_when_forged(users, world, who):
    api = api_as(users[who])
    ClientContact.objects.create(client=world.a, name="Safe", email="safe@x.test")
    before = AuditEvent.objects.filter(action="client.updated").count()
    patch = api.patch(
        f"/api/v1/models/tenancy.client/{world.a.pk}",
        {"phone": "1", "contacts": people(("Evil", "evil@x.test", ""))},
        format="json",
    )
    safe = ClientContact.objects.get()
    taken = [{"id": safe.pk, "name": "Taken", "email": "evil@x.test", "role": ""}]
    post = api.post(
        "/api/v1/models/tenancy.client/",
        {"name": "N", "slug": "n", "contacts": taken},
        format="json",
    )
    assert patch.status_code == 403 and post.status_code == 400, post.content
    assert list(ClientContact.objects.values_list("email", "client")) == [
        ("safe@x.test", world.a.pk)
    ]
    assert not Client.objects.filter(name="N").exists()
    # the New form has People lines: they go to the client they add, never to another
    own = {"name": "Own", "slug": "own", "contacts": people(("Mine", "mine@x.test", ""))}
    assert api.post("/api/v1/models/tenancy.client/", own, format="json").status_code == 201
    assert list(ClientContact.objects.filter(client=world.a)) == [safe]
    assert ClientContact.objects.get(email="mine@x.test").client.name == "Own"
    assert AuditEvent.objects.filter(action="client.updated").count() == before


def test_the_audit_event_names_the_changed_fields_and_lines(admin_api, world):
    keep = ClientContact.objects.create(client=world.a, name="Keep", email="keep@x.test")
    ClientContact.objects.create(client=world.a, name="Drop", email="drop@x.test")
    admin_api.patch(
        f"/api/v1/models/tenancy.client/{world.a.pk}",
        {
            "phone": "42",
            "name": world.a.name,
            "contacts": [
                {"id": keep.pk, "name": "Keep", "email": "keep@x.test", "role": "CTO"},
                {"name": "New", "email": "new@x.test", "role": ""},
            ],
        },
        format="json",
    )
    event = AuditEvent.objects.get(action="client.updated")
    assert event.target_id == str(world.a.pk) and event.target_type == "tenancy.client"
    assert event.client_id is None  # the PROTECT link would stop the client being deleted
    assert event.detail == {
        "fields": "phone",
        "lines": "added new@x.test; changed keep@x.test; removed drop@x.test",
    }
    assert "42" not in json.dumps(event.detail)  # the values stay out, only the names


def test_a_scoped_consultant_sees_only_their_clients_people(users, world):
    ClientContact.objects.create(client=world.a, name="A person", email="a-person@x.test")
    ClientContact.objects.create(client=world.b, name="B person", email="b-person@x.test")
    world.a.tax_id, world.b.tax_id = "TAX-A", "TAX-B"
    world.a.save()
    world.b.save()
    consultant = make_user("u6f-consultant")
    Grant.objects.create(
        user=consultant, role=Role.objects.get(key="functional_consultant"), client=world.a
    )
    api = api_as(consultant)
    listed = api.get("/api/v1/models/tenancy.client/").json()["results"]
    assert [row["name"] for row in listed] == ["A"]
    assert [
        c["email"]
        for c in api.get(f"/api/v1/models/tenancy.client/{world.a.pk}").json()["contacts"]
    ] == ["a-person@x.test"]
    assert api.get(f"/api/v1/models/tenancy.client/{world.b.pk}").status_code == 404
    for term in ("b-person", "TAX-B"):
        assert api.get("/api/v1/models/tenancy.client/", {"search": term}).json()["results"] == []
    found = api.get("/api/v1/models/tenancy.client/", {"search": "TAX-A"}).json()["results"]
    assert [row["name"] for row in found] == ["A"]
    assert "b-person" not in json.dumps(api.get("/api/v1/models/tenancy.client/").json())


def test_search_matches_the_clients_email_and_tax_number(admin_api, world):
    Client.objects.filter(pk=world.b.pk).update(email="billing@bee.test", tax_id="NTN-777")
    for term in ("billing@bee", "NTN-777"):
        rows = admin_api.get("/api/v1/models/tenancy.client/", {"search": term}).json()["results"]
        assert [r["name"] for r in rows] == ["B"]


def test_the_form_declares_people_as_lines_and_email_phone_as_optional_columns(admin_api):
    view = admin_api.get("/api/v1/views/tenancy.Client").json()
    names = {n["key"]: n for g in view["form"]["children"] for n in g.get("children", [])}
    people_node = names["contacts"]
    assert people_node["widget"] == "line_table" and people_node["block"] is True
    assert [c["name"] for c in people_node["input"]["columns"]] == ["name", "email", "role"]
    assert people_node["input"]["reorderable"] is False
    columns = {c["key"]: c for c in view["list"]["children"]}
    assert columns["email"]["optional"] and columns["phone"]["optional"]
    assert not columns["name"].get("optional")
    visible = admin_api.get("/api/v1/view-preferences/tenancy.Client").json()["columns"]
    assert "email" not in visible and "phone" not in visible and "name" in visible


def test_a_person_who_chose_his_columns_keeps_them_when_one_is_hidden_at_first(admin_api):
    url = "/api/v1/view-preferences/accounts.User"
    assert admin_api.get(url).json()["columns"] == ["display_name", "access", "status"]
    chosen = ["display_name", "username", "email", "status"]
    assert admin_api.patch(url, {"columns": chosen}, format="json").status_code == 200
    assert admin_api.get(url).json()["columns"] == chosen
