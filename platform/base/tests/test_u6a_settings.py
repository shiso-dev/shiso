"""U6a: People and access, Roles and Service accounts are administrator-only Settings screens."""

import pytest

from base.accounts.models import Grant, Role, User
from base.audit.models import AuditEvent
from base.tracking import track

from .actions_helpers import actor
from .authority_helpers import world as world
from .invitations_grants_helpers import api_as, make_admin
from .mfa_helpers import add_totp

pytestmark = pytest.mark.django_db
TABS = {
    "base.accounts_user_menu",
    "base.accounts_role_menu",
    "base.accounts_serviceaccount_menu",
    "base.accounts_menu_security",
    "base.modules_module_menu",
    "backup.backup_menu_backups",
    "source.source_menu_code",
    "deploy.deploy_menu_deployments",
    "base.mail_server_mailserver_menu",
    "monitoring.monitoring_alertrule_menu",
    "monitoring.monitoring_channel_menu",
    "monitoring.monitoring_alertrecipient_menu",
    "monitoring.monitoring_maintenancewindow_menu",
    "base.vault_secret_menu",
    "base.audit_auditevent_menu",
    "base.configuration_setting_menu",
}


def settings_keys(api) -> set[str]:
    tree = api.get("/api/v1/navigation?version=2").json()
    return {
        item["key"]
        for group in tree["apps"]
        if group["key"] == "base.menu_settings"
        for item in group["items"]
    }


def test_administrator_has_the_four_settings_tabs_and_the_people_list(world):
    api = api_as(make_admin("u6a-admin"))
    assert settings_keys(api) == TABS
    views = api.get("/api/v1/views/accounts.User")
    assert views.status_code == 200
    assert views.json()["resource"]["route"] == "/access"
    assert api.get("/api/v1/views/accounts.Role").json()["resource"]["route"] == "/roles"
    accounts = api.get("/api/v1/views/accounts.serviceaccount").json()
    assert accounts["resource"]["route"] == "/service-accounts"


@pytest.mark.parametrize("role", ["developer", "functional_consultant"])
def test_other_roles_get_no_tab_and_a_404(world, role):
    api = api_as(actor(world, role, make_admin("u6a-admin")))
    assert settings_keys(api) == set()
    assert api.get("/api/v1/views/accounts.User").status_code == 404
    assert api.get("/api/v1/views/accounts.Role").status_code == 404
    assert api.get("/api/v1/views/accounts.serviceaccount").status_code == 404


def test_grant_rows_name_the_person_role_and_scope(world):
    admin = make_admin("u6a-admin")
    user = actor(world, "developer", admin)
    api = api_as(admin)
    rows = {r["user"]: r for r in api.get("/api/v1/models/accounts.grant/").json()["results"]}
    assert rows[user.pk]["role_name"] == "Developer"
    assert rows[user.pk]["scope_label"] == f"{world.a.name} (client)"
    assert rows[admin.pk]["scope_label"] == "Everything"


def test_inactive_and_service_accounts_are_not_offered_and_hold_no_grant(world):
    admin = make_admin("u6a-admin")
    former = User.objects.create(username="former-client", is_active=False)
    api = api_as(admin)
    User.objects.update_or_create(username="former-client", defaults={"is_archived": True})
    sa = User.objects.create(
        username="svc-x", is_service_account=True, service_account_owner=admin, is_active=True
    )
    offered = api.get("/api/v1/models/accounts.user/", {"is_active": 1})
    names = {u["username"] for u in offered.json()["results"]}
    assert "u6a-admin" in names and not {"former-client", sa.username} & names
    listed = {u["username"] for u in api.get("/api/v1/models/accounts.user/").json()["results"]}
    assert not {"former-client", sa.username} & listed
    assert api.get(f"/api/v1/models/accounts.user/{former.pk}").status_code == 404
    assert former.pk not in {
        r["user"] for r in api.get("/api/v1/models/accounts.grant/").json()["results"]
    }
    assert Grant.objects.filter(user=former).count() == 0


def test_role_form_saves_a_level_and_audits_it(world):
    from base.audit.models import AuditEvent

    api = api_as(make_admin("u6a-admin"))
    role = Role.objects.get(key="developer")
    before = api.get(f"/api/v1/models/accounts.role/{role.pk}").json()
    assert before["add_servers"] in ("none", "all") and "own" not in before.values()
    new = "none" if before["add_servers"] == "all" else "all"
    saved = api.patch(
        f"/api/v1/models/accounts.role/{role.pk}", {"add_servers": new}, format="json"
    )
    assert saved.status_code == 200 and saved.json()["add_servers"] == new
    assert api.get(f"/api/v1/models/accounts.role/{role.pk}").json()["add_servers"] == new
    event = AuditEvent.objects.filter(action="role.capability_changed").latest("id")
    assert event.detail["level_after"] == new
    assert (
        api.patch(
            f"/api/v1/models/accounts.role/{role.pk}", {"add_servers": "own"}, format="json"
        ).status_code
        == 400
    )
    assert (
        api.patch(
            f"/api/v1/models/accounts.role/{role.pk}", {"name": "x"}, format="json"
        ).status_code
        == 400
    )
    assert Role.objects.get(pk=role.pk).name == role.name


def test_person_page_lists_access_and_grants_and_revokes_through_the_api(world):
    admin = make_admin("u6a-admin")
    person = actor(world, "developer", admin)
    api = api_as(admin)
    page = api.get(f"/api/v1/models/accounts.user/{person.pk}").json()
    assert page["username"] == person.username and len(page["grants"]) == 1
    made = api.post(
        "/api/v1/models/accounts.grant/",
        {"user": person.pk, "role": "functional_consultant", "client": world.a.pk},
        format="json",
    )
    assert made.status_code == 201
    scopes = {
        g["scope_label"]
        for g in api.get(f"/api/v1/models/accounts.user/{person.pk}").json()["grants"]
    }
    assert any("(client)" in s for s in scopes)
    assert api.delete(f"/api/v1/models/accounts.grant/{made.json()['id']}").status_code == 204
    assert len(api.get(f"/api/v1/models/accounts.user/{person.pk}").json()["grants"]) == 1
    person.is_archived = True
    person.save()
    assert api.get(f"/api/v1/models/accounts.user/{person.pk}").status_code == 404
    assert api.get("/api/v1/models/accounts.serviceaccount/").status_code == 200


def test_people_list_shows_access_and_status_and_a_new_person_is_listed_uninvited(world):
    admin = make_admin("u6a-admin")
    dev = actor(world, "developer", admin)
    api = api_as(admin)
    created = api.post(
        "/api/v1/models/accounts.user/",
        {"first_name": "Nia", "last_name": "Ali", "username": "nia", "email": "nia@example.com"},
        format="json",
        headers={"Idempotency-Key": "u6a-nia"},
    )
    assert created.status_code == 201, created.content
    rows = {r["username"]: r for r in api.get("/api/v1/models/accounts.user/").json()["results"]}
    assert rows["nia"]["status"] == "Not invited" and rows["nia"]["access"] == "No access"
    assert rows["nia"]["display_name"] == "Nia Ali"
    assert rows[dev.username]["status"] == "Active"
    assert rows[dev.username]["access"] == f"Developer on {world.a.name} (client)"
    person = User.objects.get(username="nia")
    assert not person.is_active and not person.has_usable_password() and not person.tokens.exists()
    assert AuditEvent.objects.filter(action="person.created", target_id=str(person.pk)).exists()
    assert (
        api.post("/api/v1/models/accounts.user/", {"username": "x"}, format="json").status_code
        == 400
    )


def test_send_invitation_shows_the_link_once_and_again_replaces_it(world):
    admin = make_admin("u6a-admin")
    api = api_as(admin)
    person = User.objects.create(username="nia", email="nia@example.com", is_active=False)
    person.set_unusable_password()
    person.save()
    page = api.get(f"/api/v1/models/accounts.user/{person.pk}").json()
    assert (
        set(page["actions"]) == {"clear_history", "edit", "set_permission", "send_invitation"}
        and page["status"] == "Not invited"
    )
    first = api.post(f"/api/v1/models/accounts.user/{person.pk}/actions/send_invitation")
    assert first.status_code == 201 and first["Cache-Control"] == "no-store"
    url = first.json()["activation_url"]
    page = api.get(f"/api/v1/models/accounts.user/{person.pk}").json()
    assert (
        set(page["actions"]) == {"clear_history", "edit", "set_permission", "send_invitation_again"}
        and page["status"] == "Invited"
    )
    assert url not in str(page) and "activation_url" not in str(page)
    second = api.post(f"/api/v1/models/accounts.user/{person.pk}/actions/send_invitation").json()[
        "activation_url"
    ]
    assert second != url and person.tokens.filter(used_at__isnull=True).count() == 1
    assert AuditEvent.objects.filter(action="invitation.created").count() == 2
    person.is_active = True
    person.save()
    track(person, None)
    assert (
        api.post(f"/api/v1/models/accounts.user/{person.pk}/actions/send_invitation").status_code
        == 400
    )
    assert set(api.get(f"/api/v1/models/accounts.user/{person.pk}").json()["actions"]) == {
        "clear_history",
        "edit",
        "set_permission",
        "deactivate",
        "reset_sign_in",
        "sign_out_everywhere",
    }


def test_the_migration_archives_only_former_client_users(world):
    import importlib

    from django.apps import apps as django_apps
    from django.contrib.auth.hashers import make_password

    from base.tenancy.models import ClientContact

    ClientContact.objects.create(client=world.a, name="Former", email="former@x.test")
    unusable = make_password(None)
    gone = User.objects.create(
        username="gone", email="former@x.test", is_active=False, password=unusable
    )
    deactivated_staff = User.objects.create(
        username="staff-off", email="staff@x.test", is_active=False, password=unusable
    )
    never_invited = User.objects.create(username="fresh", is_active=False, password=unusable)
    with_grant = User.objects.create(
        username="mixed", email="former@x.test", is_active=False, password=unusable
    )
    Grant.objects.create(user=with_grant, role=Role.objects.get(key="developer"))
    importlib.import_module("base.accounts.migrations.0015_user_is_archived").archive(
        django_apps, None
    )
    flags = {
        u.username: User.objects.get(pk=u.pk).is_archived
        for u in (gone, deactivated_staff, never_invited, with_grant)
    }
    assert flags == {"gone": True, "staff-off": False, "fresh": False, "mixed": False}


def staff(username: str, active: bool = True) -> User:
    user = User.objects.create(username=username, email=f"{username}@x.test", is_active=active)
    user.set_password("a-long-passphrase-1")  # signed in before: a usable password
    user.save()
    return user


def test_deactivate_and_reactivate_keep_access_audit_and_end_the_session(world):
    from django.test import Client as WebClient

    admin = make_admin("u6a-admin")
    person = staff("leaver")
    add_totp(person)  # every person has two-step sign-in
    grant = Grant.objects.create(user=person, role=Role.objects.get(key="developer"))
    web = WebClient()
    web.force_login(person)
    assert web.get("/api/v1/navigation").status_code == 200
    api = api_as(admin)
    row = api.get(f"/api/v1/models/accounts.user/{person.pk}").json()
    assert row["status"] == "Active" and set(row["actions"]) == {
        "clear_history",
        "edit",
        "set_permission",
        "deactivate",
        "reset_sign_in",
        "sign_out_everywhere",
    }
    assert (
        api.post(f"/api/v1/models/accounts.user/{person.pk}/actions/deactivate").status_code == 200
    )
    person.refresh_from_db()
    assert not person.is_active and Grant.objects.filter(pk=grant.pk).exists()
    assert web.get("/api/v1/navigation").status_code in (401, 403)  # the old session is dead
    row = api.get(f"/api/v1/models/accounts.user/{person.pk}").json()
    assert row["status"] == "Inactive" and set(row["actions"]) == {
        "clear_history",
        "edit",
        "set_permission",
        "reactivate",
    }
    assert row["access"] == "Developer (Everything)" or "Developer" in row["access"]
    assert (
        api.post(f"/api/v1/models/accounts.user/{person.pk}/actions/reactivate").status_code == 200
    )
    person.refresh_from_db()
    assert person.is_active and person.grants.count() == 1
    kinds = list(
        AuditEvent.objects.filter(action__startswith="person.").values_list("action", flat=True)
    )
    assert "person.deactivated" in kinds and "person.reactivated" in kinds


def test_deactivate_refuses_self_the_last_administrator_and_non_people(world):
    from base.accounts import action_checks
    from base.accounts.authority import AuthorityContext

    admin = make_admin("u6a-admin")
    api = api_as(admin)
    own = api.get(f"/api/v1/models/accounts.user/{admin.pk}").json()["actions"]["deactivate"]
    assert not own["allowed"] and "yourself" in own["reason"]
    assert (
        api.post(f"/api/v1/models/accounts.user/{admin.pk}/actions/deactivate").status_code == 400
    )
    other = make_admin("u6a-second")
    assert api.get(f"/api/v1/models/accounts.user/{other.pk}").json()["actions"]["deactivate"][
        "allowed"
    ]
    # The last-administrator rule, asked by a different administrator context.
    ctx = AuthorityContext(user_id=other.pk, is_administrator=True)
    assert action_checks.check_deactivate_person(ctx, admin) is None  # two administrators
    other.is_active = False
    other.save()
    track(other, None)
    reason = action_checks.check_deactivate_person(ctx, admin)
    assert reason and "last administrator" in reason
    other.is_active = True
    other.save()
    track(other, None)
    sa = User.objects.create(username="svc-y", is_service_account=True, service_account_owner=admin)
    assert api.post(f"/api/v1/models/accounts.user/{sa.pk}/actions/deactivate").status_code == 404


def test_reactivate_refuses_former_client_users_and_unknown_state(world):
    admin = make_admin("u6a-admin")
    api = api_as(admin)
    former = staff("former-c", active=False)
    User.objects.filter(pk=former.pk).update(is_archived=True)
    assert (
        api.post(f"/api/v1/models/accounts.user/{former.pk}/actions/reactivate").status_code == 404
    )
    active = staff("still-here")
    assert (
        api.post(f"/api/v1/models/accounts.user/{active.pk}/actions/reactivate").status_code == 400
    )


def test_four_statuses_and_the_inactive_filter(world):
    admin = make_admin("u6a-admin")
    api = api_as(admin)
    staff("active-one")
    off = staff("off-one", active=False)
    invited = User.objects.create(username="inv-one", email="i@x.test", is_active=False)
    invited.set_unusable_password()
    invited.save()
    api.post(f"/api/v1/models/accounts.user/{invited.pk}/actions/send_invitation")
    fresh = User.objects.create(username="fresh-one", email="f@x.test", is_active=False)
    fresh.set_unusable_password()
    fresh.save()

    def statuses(query: str = "") -> dict[str, str]:
        rows = api.get(f"/api/v1/models/accounts.user/{query}").json()["results"]
        return {r["username"]: r["status"] for r in rows}

    default = statuses()
    assert default["active-one"] == "Active" and default["inv-one"] == "Invited"
    assert default["fresh-one"] == "Not invited" and "off-one" not in default
    assert statuses("?filter=inactive") == {"off-one": "Inactive"}
    assert api.get(f"/api/v1/models/accounts.user/{off.pk}").json()["status"] == "Inactive"
    assert api.get(f"/api/v1/models/accounts.user/{off.pk}").json()["actions"].keys() == {
        "clear_history",
        "edit",
        "set_permission",
        "reactivate",
    }


def test_a_former_client_user_cannot_be_granted_access(world):
    admin = make_admin("u6a-admin")
    former = staff("former-d", active=False)
    User.objects.filter(pk=former.pk).update(is_archived=True)
    body = {"user": former.pk, "role": "developer", "client": world.a.pk}
    assert (
        api_as(admin).post("/api/v1/models/accounts.grant/", body, format="json").status_code == 400
    )
    assert not Grant.objects.filter(user=former).exists()


def test_role_levels_come_with_readable_labels(world):
    api = api_as(make_admin("u6a-admin"))
    role = Role.objects.get(key="developer")
    body = api.get(f"/api/v1/models/accounts.role/{role.pk}").json()
    names = {"none": "None", "assigned": "Assigned only", "all": "All"}
    for capability in ("discover_hosts", "adopt_inventory", "add_servers"):
        assert body[f"{capability}_label"] == names[body[capability]]
    from base.accounts.role_settings import RoleSettingsSerializer

    choices = RoleSettingsSerializer().fields["adopt_inventory"].choices  # type: ignore[attr-defined]
    assert dict(choices) == names


def test_an_administrator_edits_a_person(world):
    admin = make_admin("u6a-admin")
    person = User(username="edit-me", email="old@example.com", is_active=False)
    person.set_unusable_password()
    person.save()
    api = api_as(admin)
    url = f"/api/v1/models/accounts.user/{person.pk}"
    assert api.get(url).json()["actions"]["send_invitation"]["allowed"] is True
    assert api.get(url).json()["actions"]["edit"]["allowed"] is True
    saved = api.patch(
        url,
        {"first_name": "Edie", "last_name": "Mee", "email": "new@example.com"},
        format="json",
    )
    assert saved.status_code == 200
    person.refresh_from_db()
    assert (person.first_name, person.last_name, person.email) == ("Edie", "Mee", "new@example.com")
    event = AuditEvent.objects.filter(action="person.updated").latest("id")
    assert event.detail["changed"] == "email, first_name, last_name"
    renamed = api.patch(url, {"username": "someone-else"}, format="json")  # U6d: allowed
    assert renamed.status_code == 200
    person.refresh_from_db()
    assert person.username == "someone-else"
    assert api.patch(url, {"email": ""}, format="json").status_code == 400
    assert api.patch(url, {"email": "not-an-email"}, format="json").status_code == 400


def test_the_person_form_edits_the_name_and_the_username(world):
    api = api_as(make_admin("u6a-admin"))
    form = api.get("/api/v1/views/accounts.User").json()["form"]
    nodes = [c for g in form["children"] if g["type"] == "group" for c in g["children"]]
    username = [c for c in nodes if c.get("field") == "username"]
    assert len(username) == 1 and "input" in username[0] and "visible" not in username[0]
    header = next(c for c in form["children"] if c["type"] == "header")
    assert any(b.get("action") == "edit" for b in header["children"])
