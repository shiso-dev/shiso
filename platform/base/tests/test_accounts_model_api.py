"""Accounts on the generic model API (MOD0 part 2c): the old answers and every protection kept."""

from typing import Any

import pytest

from base.accounts.models import Grant, IdempotencyRecord, PersonCapability, Role, User
from base.audit.models import AuditEvent
from base.tenancy.models import Client

from .invitations_grants_helpers import api_as, make_admin, make_user

pytestmark = pytest.mark.django_db

G = "/api/v1/models"


@pytest.fixture
def admin() -> User:
    return make_admin()


@pytest.fixture
def acme() -> Client:
    return Client.objects.create(name="Acme", slug="acme")


def denied() -> int:
    return AuditEvent.objects.filter(action="api.denied", outcome="denied").count()


def key(value: str) -> dict[str, Any]:
    return {"HTTP_IDEMPOTENCY_KEY": value}


def make_sa(admin: User, name: str = "ci") -> int:
    response = api_as(admin).post(
        f"{G}/accounts.serviceaccount/", {"name": name, "owner": admin.pk}, format="json"
    )
    assert response.status_code == 201, response.content
    return int(response.json()["id"])


# --- the generic routes -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "generic",
    [
        "accounts.user",
        "accounts.grant",
        "accounts.role",
        "accounts.serviceaccount",
        "accounts.invitation",
        "accounts.apitoken",
    ],
)
def test_a_person_without_administrator_access_is_refused_every_read(generic):
    dev = make_user("dev")
    assert api_as(dev).get(f"{G}/{generic}/").status_code == 403


def test_person_detail_and_edit_through_the_generic_actions(admin):
    ana = make_user("ana")
    one = api_as(admin).get(f"{G}/accounts.user/{ana.pk}").json()
    assert one == api_as(admin).get(f"/api/v1/models/accounts.user/{ana.pk}").json()
    done = api_as(admin).patch(f"{G}/accounts.user/{ana.pk}", {"first_name": "Ana"}, format="json")
    assert done.status_code == 200 and done.json()["first_name"] == "Ana"
    assert (
        api_as(admin)
        .patch(f"/api/v1/models/accounts.user/{ana.pk}", {"last_name": "L"}, format="json")
        .status_code
        == 200
    )


# --- scope: service accounts and former client users are not people ------------------------------


def test_a_service_account_is_not_a_person_on_the_generic_route(admin):
    sa = make_sa(admin)
    assert api_as(admin).get(f"{G}/accounts.user/{sa}").status_code == 404
    assert api_as(admin).get(f"{G}/accounts.serviceaccount/{sa}").status_code == 200


def test_an_archived_user_is_not_a_person_on_the_generic_route(admin):
    gone = make_user("gone")
    User.objects.filter(pk=gone.pk).update(is_archived=True)
    assert api_as(admin).get(f"{G}/accounts.user/{gone.pk}").status_code == 404


def _usernames(response: Any) -> set[str]:
    assert response.status_code == 200, response.content
    return {row["username"] for row in response.json()["results"]}


def test_archived_rows_are_hidden_unless_the_lists_domain_asks_for_them(admin):
    make_user("gone")
    User.objects.filter(username="gone").update(is_archived=True)
    client = api_as(admin)
    assert "gone" not in _usernames(client.get(f"{G}/accounts.user/"))
    assert "gone" in _usernames(client.get(f"{G}/accounts.user/?filter=archived"))
    # the parameter of the first attempt no longer exists
    assert "gone" not in _usernames(client.get(f"{G}/accounts.user/?archived=true"))


# --- grants need the administrator, on every route -------------------------------------------


def test_grant_access_without_configure_access_is_refused_and_audited(admin, acme):
    dev, target = make_user("dev"), make_user("target")
    before, rows = denied(), Grant.objects.count()
    body = {"user": target.pk, "role": "developer", "client": acme.pk}
    for url in (f"{G}/accounts.grant/", "/api/v1/models/accounts.grant/"):
        assert api_as(dev).post(url, body, format="json").status_code == 403
    assert Grant.objects.count() == rows
    assert denied() == before + 2
    ok = api_as(admin).post(f"{G}/accounts.grant/", body, format="json")
    assert ok.status_code == 201 and Grant.objects.count() == rows + 1


def test_revoke_a_grant_through_the_generic_actions_and_the_last_administrator_stays(admin, acme):
    target = make_user("t")
    developer = Role.objects.get(key="developer")
    one = Grant.objects.create(user=target, role=developer, client=acme)
    two = Grant.objects.create(user=target, role=developer, client=acme)
    assert api_as(admin).delete(f"{G}/accounts.grant/{one.pk}").status_code == 204
    assert api_as(admin).delete(f"/api/v1/models/accounts.grant/{two.pk}").status_code == 204
    last = Grant.objects.get(user=admin)
    assert api_as(admin).delete(f"{G}/accounts.grant/{last.pk}").status_code == 400
    assert (
        api_as(admin).patch(f"{G}/accounts.grant/{last.pk}", {}, format="json").status_code == 405
    )


# --- permission overrides are administrator-only ---------------------------------------------


def test_a_non_administrator_cannot_set_a_permission_override(admin):
    dev, ana = make_user("dev"), make_user("ana")
    before = denied()
    for name in ("set_permission", "clear_permission"):
        r = api_as(dev).post(
            f"{G}/accounts.user/{ana.pk}/actions/{name}",
            {"capability": "view_logs", "level": "all"},
            format="json",
        )
        assert r.status_code == 403
    assert not PersonCapability.objects.filter(user=ana).exists()
    assert denied() == before + 2


def test_an_administrator_sets_and_clears_a_permission_through_the_generic_actions(admin):
    ana = make_user("ana")
    Grant.objects.create(user=ana, role=Role.objects.get(key="developer"))
    body = {"capability": "view_logs", "level": "none"}
    url = f"{G}/accounts.user/{ana.pk}/actions/set_permission"
    r = api_as(admin).post(url, body, format="json")
    assert r.status_code == 200, r.content
    assert PersonCapability.objects.filter(user=ana, capability="view_logs").exists()
    clear = f"{G}/accounts.user/{ana.pk}/actions/clear_permission"
    r = api_as(admin).post(clear, {"capability": "view_logs"}, format="json")
    assert r.status_code == 200 and not PersonCapability.objects.filter(user=ana).exists()


# --- a field only administrators may set -------------------------------------------------------


def test_a_non_administrator_cannot_write_is_active_or_an_override_field(admin):
    dev, ana = make_user("dev"), make_user("ana")
    User.objects.filter(pk=ana.pk).update(is_active=False)
    for url in (f"{G}/accounts.user/{ana.pk}", f"/api/v1/models/accounts.user/{ana.pk}"):
        r = api_as(dev).patch(url, {"is_active": True, "permissions": []}, format="json")
        assert r.status_code == 403
    ana.refresh_from_db()
    assert not ana.is_active
    # an administrator cannot set it through the edit either: it is not a writable field
    r = api_as(admin).patch(f"{G}/accounts.user/{ana.pk}", {"is_active": True}, format="json")
    assert r.status_code == 400 and "is_active" in r.json()


# --- secrets: shown once, never read back -----------------------------------------------------


def test_a_token_secret_is_returned_once_and_never_read_back(admin):
    sa = make_sa(admin)
    url = f"{G}/accounts.apitoken/"
    r = api_as(admin).post(url, {"service_account": sa}, format="json", **key("k1"))
    assert r.status_code == 201 and r["Cache-Control"] == "no-store"
    secret = r.json()["token"]
    assert secret
    replay = api_as(admin).post(url, {"service_account": sa}, format="json", **key("k1"))
    assert replay.json() == r.json()
    stored = "".join(str(v) for v in IdempotencyRecord.objects.values_list("payload", flat=True))
    assert secret not in stored  # kept encrypted
    token_id = r.json()["id"]
    for read in (
        url,
        f"{url}{token_id}",
    ):
        got = api_as(admin).get(read)
        assert got.status_code == 200, read
        text = got.content.decode()
        assert secret not in text and '"token"' not in text, read


def test_an_invitation_link_is_returned_once_and_never_listed(admin):
    r = api_as(admin).post(
        f"{G}/accounts.invitation/", {"email": "n@example.com", "username": "newbie"}, format="json"
    )
    assert r.status_code == 201 and r["Cache-Control"] == "no-store"
    raw = r.json()["activation_url"].rsplit("/", 1)[1]
    for url in (
        f"{G}/accounts.invitation/",
        "/api/v1/models/accounts.invitation/",
        f"{G}/accounts.user/",
    ):
        assert raw not in api_as(admin).get(url).content.decode()
    created = api_as(admin).post(
        f"{G}/accounts.user/", {"email": "a@example.com", "username": "ana"}, format="json"
    )
    ana = User.objects.get(pk=created.json()["id"])
    new = api_as(admin).post(
        f"{G}/accounts.user/{ana.pk}/actions/send_invitation", {}, format="json"
    )
    assert new.status_code == 201 and new["Cache-Control"] == "no-store"
    assert "/invite/" in new.json()["activation_url"]
    assert "/invite/" not in api_as(admin).get(f"{G}/accounts.user/{ana.pk}").content.decode()


# --- actions: declared names only --------------------------------------------------------------


@pytest.mark.parametrize(
    "generic",
    [
        "accounts.user",
        "accounts.grant",
        "accounts.serviceaccount",
        "accounts.apitoken",
        "accounts.role",
    ],
)
def test_an_undeclared_action_is_404_for_an_administrator(admin, generic):
    pk = admin.pk if generic == "accounts.user" else 1
    detail = api_as(admin).post(f"{G}/{generic}/{pk}/actions/not_declared", {}, format="json")
    listed = api_as(admin).post(f"{G}/{generic}/actions/not_declared", {}, format="json")
    assert detail.status_code == listed.status_code == 404


def test_deactivate_and_reactivate_a_person_through_the_generic_actions(admin):
    ana = make_user("ana")
    ana.is_active = True
    ana.save()
    r = api_as(admin).post(f"{G}/accounts.user/{ana.pk}/actions/deactivate", {}, format="json")
    assert r.status_code == 200 and r.json()["is_active"] is False
    r = api_as(admin).post(
        f"/api/v1/models/accounts.user/{ana.pk}/actions/reactivate", {}, format="json"
    )
    assert r.status_code == 200
    me = api_as(admin).post(
        f"/api/v1/models/accounts.user/{admin.pk}/actions/deactivate", {}, format="json"
    )
    assert me.status_code == 400  # the service keeps refusing the state, as before


def test_deactivate_a_service_account_through_the_generic_actions(admin):
    sa, sb = make_sa(admin), make_sa(admin, "b")
    url = f"{G}/accounts.serviceaccount/{sa}/actions/deactivate"
    assert api_as(admin).post(url, {}, format="json").status_code == 204
    old = f"/api/v1/models/accounts.serviceaccount/{sb}/actions/deactivate"
    assert api_as(admin).post(old, {}, format="json").status_code == 204


def test_role_levels_are_edited_by_an_administrator_only(admin):
    role = Role.objects.get(key="developer")
    dev = make_user("dev")
    url = f"{G}/accounts.role/{role.pk}"
    assert api_as(dev).patch(url, {}, format="json").status_code == 403
    assert api_as(admin).get(url).status_code == 200
    old = f"/api/v1/models/accounts.role/{role.pk}"
    levels = {"add_servers": "all"}
    assert api_as(admin).patch(old, levels, format="json").status_code == 200
    assert api_as(admin).post(f"{G}/accounts.role/", {}, format="json").status_code in (403, 405)


def test_a_writable_field_hidden_from_the_role_is_refused_on_the_route(admin, monkeypatch):
    """A role that may not see a field may not set it either (the field exists, so only the
    visible clause of `reject_undeclared` stops it)."""
    from base.accounts.api import PersonSerializer

    ana = make_user("ana")
    monkeypatch.setattr(
        PersonSerializer, "visible_fields", lambda self: set(self.fields) - {"first_name"}
    )
    for url in (f"{G}/accounts.user/{ana.pk}", f"/api/v1/models/accounts.user/{ana.pk}"):
        r = api_as(admin).patch(url, {"first_name": "Hidden"}, format="json")
        assert r.status_code == 400 and "first_name" in r.json()
    ana.refresh_from_db()
    assert ana.first_name == ""
