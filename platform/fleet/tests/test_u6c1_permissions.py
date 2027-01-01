"""U6c1: per-person permissions (decision 0135), server side. Written before the code."""

import re
from pathlib import Path

import pytest
from allauth.mfa.models import Authenticator
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from lxml import etree

from base.accounts import level_sets, role_levels, services
from base.accounts.authority import AuthorityContext, has_capability
from base.accounts.level_sets import READ_BY_FEATURES
from base.accounts.models import Grant, PersonCapability, Role, RoleCapability, User
from base.audit.models import AuditEvent
from base.tests.actions_helpers import ROLES, actor
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user, require_mfa_for
from base.tests.mfa_helpers import add_totp
from base.tests.operations_helpers import client_target
from base.tests.u6c1_permissions_helpers import dev
from base.tracking import track
from fleet.agents.access import may_add_servers
from fleet.operations import approvals

from .approvals_helpers import approve
from .operations_helpers import create

pytestmark = pytest.mark.django_db
CAPS = list(level_sets.LEVELS)


def set_perm(api, user: User, capability: str, level: str):
    return api.post(
        f"/api/v1/models/accounts.user/{user.pk}/actions/set_permission",
        {"capability": capability, "level": level},
        format="json",
    )


def clear_perm(api, user: User, capability: str):
    return api.post(
        f"/api/v1/models/accounts.user/{user.pk}/actions/clear_permission",
        {"capability": capability},
        format="json",
    )


def override(user: User, capability: str, level: str) -> None:
    PersonCapability.objects.create(user=user, capability=capability, level=level)


def view(user: User, capability: str = "approve_prod_change") -> AuthorityContext:
    return AuthorityContext.for_user(user, capability)


# --- rule 8: every capability has an allowed set, derived from the approved matrix -----------


def test_levels_cover_every_capability_and_every_seeded_level():
    assert set(role_levels.LEVELS) == set(CAPS) and len(CAPS) == 25
    for row in RoleCapability.objects.all():
        assert row.level in role_levels.LEVELS[row.capability], (row.capability, row.level)
    assert all("none" in levels for levels in role_levels.LEVELS.values())
    assert all(
        level in role_levels.LEVEL_LABELS for s in role_levels.LEVELS.values() for level in s
    )


def test_levels_equal_the_seeded_matrix_plus_none():
    seeded: dict[str, set[str]] = {}
    roles = Path(__file__).resolve().parents[2] / "base/accounts/data/accounts_role_data.xml"
    for record in etree.parse(str(roles)).iter("record"):
        if record.get("model") == "accounts.RoleCapability":
            fields = {f.get("name"): f.text for f in record.iter("field")}
            seeded.setdefault(fields["capability"], set()).add(fields["level"])
    assert seeded
    for capability, levels in seeded.items():
        # every seeded level is offered; `adopt_inventory` also offers `assigned`, seeded nowhere
        assert levels | {"none"} <= role_levels.LEVELS[capability], capability
    assert "own" not in {level for s in role_levels.LEVELS.values() for level in s}


# --- rules 1 to 3: effective level --------------------------------------------------------------


def test_a_raise_applies_inside_the_grant_only(world):
    user = dev(world)
    assert view(user).granted_client_ids == frozenset()  # developers cannot approve
    override(user, "approve_prod_change", "all")
    ctx = view(user)
    assert ctx.granted_client_ids == {world.a.pk} and world.b.pk not in ctx.client_ids
    assert has_capability(user, "approve_prod_change", [{"type": "client", "id": world.a.pk}])
    assert not has_capability(user, "approve_prod_change", [{"type": "client", "id": world.b.pk}])


def test_a_lower_removes_the_permission_inside_the_grant(world):
    user = dev(world)
    assert view(user, "view_inventory").client_ids == {world.a.pk}
    override(user, "view_inventory", "none")
    assert view(user, "view_inventory").client_ids == frozenset()


def test_a_raise_needs_a_live_grant(world):
    nobody = make_user("nobody")
    override(nobody, "approve_prod_change", "all")
    assert view(nobody) == AuthorityContext(user_id=nobody.pk)
    expired = dev(world, "expired")
    Grant.objects.filter(user=expired).update(expires_at=timezone.now())
    override(expired, "approve_prod_change", "all")
    assert view(expired).granted_client_ids == frozenset()
    gone = dev(world, "gone")
    override(gone, "approve_prod_change", "all")
    gone.is_active = False
    gone.save()
    track(gone, None)
    assert view(gone).granted_client_ids == frozenset()


def test_the_override_is_the_same_for_every_access_line(world):
    user = dev(world)
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.b)
    override(user, "approve_prod_change", "all")
    assert view(user).granted_client_ids == {world.a.pk, world.b.pk}


def test_discovery_and_adding_servers_follow_the_override(world):
    user = dev(world)
    assert not AuthorityContext.for_user(user).holds(
        "discover_hosts", "all"
    ) and not may_add_servers(user)
    override(user, "discover_hosts", "all")
    override(user, "add_servers", "all")
    user = User.objects.get(pk=user.pk)  # may_add_servers caches on the instance
    assert AuthorityContext.for_user(user).holds("discover_hosts", "all") and may_add_servers(user)
    PersonCapability.objects.filter(capability="add_servers").update(level="none")
    assert not may_add_servers(User.objects.get(pk=user.pk))


def test_a_context_still_takes_three_queries_with_overrides(world, django_assert_num_queries):
    user = dev(world)
    override(user, "view_inventory", "none")
    override(user, "discover_hosts", "all")
    with django_assert_num_queries(1):  # no grant survives the lowered capability
        AuthorityContext.for_user(user, "view_inventory")
    override(user, "approve_prod_change", "all")
    # "View projects" at None: no line reaches anything, so only the grants are read
    with django_assert_num_queries(1):
        AuthorityContext.for_user(user, "approve_prod_change")
    with django_assert_num_queries(1):
        AuthorityContext.for_user(user)


# --- rule 5: service accounts ----------------------------------------------------------------


def test_a_service_account_keeps_the_intersection_with_its_owner(world):
    admin = make_admin()
    owner = dev(world)
    sa = services.create_service_account(admin, owner, "ci")
    services.create_grant(admin, sa, Role.objects.get(key="developer"), world.a)
    assert view(sa, "view_inventory").client_ids == {world.a.pk}
    override(owner, "view_inventory", "none")  # lowering the owner removes it from the account
    assert view(sa, "view_inventory").client_ids == frozenset()
    PersonCapability.objects.all().delete()
    override(owner, "approve_prod_change", "all")  # raising the owner adds nothing to the account
    assert view(sa).granted_client_ids == frozenset()
    override(sa, "approve_prod_change", "all")  # the account's own override is its own raise...
    assert view(sa).granted_client_ids == {world.a.pk}
    PersonCapability.objects.filter(user=owner).delete()  # ...still capped by its owner
    assert view(sa).granted_client_ids == frozenset()


# --- rule 6: approvals -----------------------------------------------------------------------


def test_lowering_the_approvers_permission_ends_their_approval(world, monkeypatch):
    monkeypatch.setattr(approvals, "involves_production", lambda operation: False)  # not the code
    user = dev(world)
    override(user, "approve_prod_change", "all")
    approve(user, create(user, [client_target(world.a)], "k"))
    from fleet.operations.models import Approval

    approval = Approval.objects.get()
    assert approvals.approval_is_valid(approval)
    PersonCapability.objects.filter(user=user).update(level="none")
    assert not approvals.approval_is_valid(approval)


def test_a_raise_still_needs_the_mfa_the_role_requires(world):
    require_mfa_for("developer")
    user = dev(world)
    Authenticator.objects.filter(user=user).delete()
    override(user, "approve_prod_change", "all")
    assert view(user).granted_client_ids == frozenset()
    add_totp(user)
    assert view(user).granted_client_ids == {world.a.pk}


# --- rule 4 and the API --------------------------------------------------------------------------


def test_set_and_clear_are_audited_and_idempotent(world):
    admin, user = make_admin(), dev(world)
    api = api_as(admin)
    first = set_perm(api, user, "approve_prod_change", "all")
    assert first.status_code == 200, first.content
    again = set_perm(api, user, "approve_prod_change", "all")
    assert again.status_code == 200
    [event] = AuditEvent.objects.filter(action="person.permission_changed")
    assert event.detail["capability"] == "approve_prod_change"
    assert (event.detail["level_before"], event.detail["level_after"]) == ("Same as role", "all")
    cleared = clear_perm(api, user, "approve_prod_change")
    assert cleared.status_code == 200
    assert (
        clear_perm(api, user, "approve_prod_change").status_code == 200
    )  # clearing nothing is fine
    assert not PersonCapability.objects.exists()
    last = AuditEvent.objects.filter(action="person.permission_changed").latest("id")
    assert last.detail["level_after"] == "Same as role"


def test_the_person_shows_each_capability_with_role_override_and_effective(world):
    admin, user = make_admin(), dev(world)
    override(user, "approve_prod_change", "all")
    body = api_as(admin).get(f"/api/v1/models/accounts.user/{user.pk}").json()
    rows = {p["capability"]: p for p in body["permissions"]}
    assert set(rows) == READ_BY_FEATURES  # the rest are hidden until a feature reads them (0148)
    row = rows["approve_prod_change"]
    assert row["override"] == "all" and row["differs"] is True
    [line] = row["lines"]
    assert (line["role_level"], line["effective_level"]) == ("none", "all")
    assert rows["view_inventory"]["override"] is None and rows["view_inventory"]["differs"] is False
    assert {c["value"] for c in row["choices"]} == {
        "same",
        *role_levels.LEVELS["approve_prod_change"],
    }  # U6d


def test_bad_levels_and_capabilities_are_refused(world):
    admin, user = make_admin(), dev(world)
    api = api_as(admin)
    assert set_perm(api, user, "approve_prod_change", "own").status_code == 400
    assert set_perm(api, user, "host_terminal", "assigned").status_code == 400
    assert set_perm(api, user, "nonsense", "all").status_code in (
        400,
        404,
    )
    assert not PersonCapability.objects.exists()


def test_refused_targets(world):
    admin = make_admin()
    api = api_as(admin)
    sa = services.create_service_account(admin, dev(world), "ci")
    archived = make_user("former")
    archived.is_archived = True
    archived.is_active = False
    archived.save()
    track(archived, None)
    other_admin = make_admin("boss2")
    for target in (other_admin, sa, archived):
        response = set_perm(api, target, "view_logs", "none")
        assert response.status_code in (400, 404), (target.username, response.status_code)
        with pytest.raises((ValidationError, PermissionDenied)):
            from base.accounts import person_permissions

            person_permissions.set_override(admin, target, "view_logs", "none")
    assert not PersonCapability.objects.exists()


def test_the_person_actions_say_why(world):
    admin, user = make_admin(), dev(world)
    other_admin = make_admin("boss2")
    api = api_as(admin)
    assert api.get(f"/api/v1/models/accounts.user/{user.pk}").json()["actions"][
        "set_permission"
    ] == {"allowed": True}
    refused = api.get(f"/api/v1/models/accounts.user/{other_admin.pk}").json()["actions"][
        "set_permission"
    ]
    assert refused["allowed"] is False and refused["reason"]


@pytest.mark.parametrize("role", [r for r in ROLES if r != "administrator"])
def test_only_an_administrator_sets_overrides_even_with_configure_access(world, role):
    admin = make_admin()
    user = actor(world, role, admin)
    RoleCapability.objects.filter(capability="configure_access", role__grants__user=user).update(
        level="all"
    )
    override(user, "configure_access", "all")
    target = dev(world, "target")
    api = api_as(user)
    assert set_perm(api, target, "view_logs", "none").status_code in (403, 404)
    assert clear_perm(api, target, "view_logs").status_code in (403, 404)
    assert api.get(f"/api/v1/models/accounts.user/{target.pk}").status_code in (403, 404)
    assert not PersonCapability.objects.filter(user=target).exists()
    assert not AuditEvent.objects.filter(action="person.permission_changed").exists()


def test_deactivate_keeps_overrides_and_reactivate_restores_them(world):
    admin, user = make_admin(), dev(world)
    override(user, "approve_prod_change", "all")
    services.deactivate_person(admin, user)
    assert PersonCapability.objects.filter(user=user).count() == 1
    assert view(User.objects.get(pk=user.pk)).granted_client_ids == frozenset()
    services.reactivate_person(admin, user)
    assert view(User.objects.get(pk=user.pk)).granted_client_ids == {world.a.pk}


# --- role form: all capabilities, the administrator fixed ---


def test_the_role_form_edits_every_capability(world):
    admin = make_admin()
    api = api_as(admin)
    role = Role.objects.get(key="developer")
    body = api.get(f"/api/v1/models/accounts.role/{role.pk}").json()
    for capability in CAPS:
        assert capability in body and f"{capability}_label" in body
    response = api.patch(
        f"/api/v1/models/accounts.role/{role.pk}",
        {"approve_prod_change": "all", "view_logs": "sanitized"},
        format="json",
    )
    assert response.status_code == 200, response.content
    levels = dict(role.capabilities.values_list("capability", "level"))
    assert (levels["approve_prod_change"], levels["view_logs"]) == ("all", "sanitized")
    assert (
        api.patch(
            f"/api/v1/models/accounts.role/{role.pk}", {"approve_prod_change": "own"}, format="json"
        ).status_code
        == 400
    )
    assert AuditEvent.objects.filter(action="role.capability_changed").count() == 2


def test_the_administrator_role_cannot_be_edited(world):
    admin = make_admin()
    api = api_as(admin)
    role = Role.objects.get(key="administrator")
    body = api.get(f"/api/v1/models/accounts.role/{role.pk}").json()
    assert body["actions"]["edit"]["allowed"] is False and body["actions"]["edit"]["reason"]
    assert (
        api.patch(
            f"/api/v1/models/accounts.role/{role.pk}", {"configure_access": "none"}, format="json"
        ).status_code
        == 400
    )
    assert (
        api.patch(
            "/api/v1/role-capability-levels",
            {"role": "administrator", "levels": {"discover_hosts": "none"}},
            format="json",
        ).status_code
        == 400
    )
    assert RoleCapability.objects.get(role=role, capability="configure_access").level == "all"


# --- every reader goes through authority ---

ALLOWED = {"authority.py", "role_levels.py", "person_permissions.py", "models.py"}
PATTERN = re.compile(
    r"RoleCapability\.objects|capabilities__|\.capabilities\.(all|get|filter|exclude|values)"
    r"|PersonCapability"
)


def test_no_module_reads_role_levels_outside_the_authority_helpers():
    root = Path(__file__).resolve().parent.parent.parent
    offenders = []
    for path in root.rglob("*.py"):
        rel = path.relative_to(root)
        if rel.parts[0] == "node_modules" or {"tests", "migrations"} & set(rel.parts):
            continue
        if path.name in ALLOWED or path.parent.name == "models":  # the model files (4a)
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if PATTERN.search(line):
                offenders.append(f"{rel}:{number}: {line.strip()}")
    assert not offenders, "\n".join(offenders)
