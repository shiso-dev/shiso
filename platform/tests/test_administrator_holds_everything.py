"""Who has an administrator line without client, project and environment holds every permission:
a level set on the person earlier takes nothing from that line, and nobody else gains anything."""

from datetime import timedelta
from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from django.core.exceptions import ValidationError
from django.utils import timezone

from base.accounts import (
    action_reasons,
    level_sets,
    permission_files,
    person_permissions,
    services,
)
from base.accounts.authority import (
    CAPABILITY_LEVELS,
    AuthorityContext,
    Reading,
    has_capability,
)
from base.accounts.models import Grant, PersonCapability, Role, RoleCapability, User
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.mfa_helpers import add_totp
from discovery import adoption
from fleet.operations import approvals
from monitoring import recipients
from monitoring.tests.alerts_helpers import make_incident
from tests import test_view_projects_none as view

pytestmark = pytest.mark.django_db

MODELS, person, service_account = view.MODELS, view.person, view.service_account
world = view.world  # the fixture

LISTS = ("monitoring.incident", "backup.backup", "discovery.resource", "discovery.candidate")
NONE = {capability: "none" for capability in level_sets.LEVELS}
ADMIN_LINE: tuple[str, dict[str, Any]] = ("administrator", {})


def late_admin(*lines: tuple[str, dict[str, Any]]) -> User:
    """Set to None on every permission first, then given these lines."""
    user = person("late", **NONE)
    for role, scope in lines:
        Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope)
    add_totp(user)
    return user


def server_incident(world: Any) -> Any:
    return make_incident(host=world.a.resource.host)


def ids(user: User, model: str) -> tuple[int, list[int]]:
    answer = api_as(user).get(f"{MODELS}/{model}/")
    rows = answer.json()["results"] if answer.status_code == 200 else []
    return answer.status_code, sorted(row["id"] for row in rows)


def attention(user: User) -> Any:
    answer = api_as(user).get("/api/v1/attention")
    assert answer.status_code == 200
    body = answer.json()
    body.pop("server_time", None)
    return body


def rights(user: User, world: Any) -> dict[str, bool]:
    """What a person may do to each client's environment, alerts and servers."""
    found = {}
    for letter, side in (("a", world.a), ("b", world.b)):
        targets = [{"type": "environment", "id": side.env.pk}]
        for capability in level_sets.LEVELS:
            found[f"{capability} {letter}"] = has_capability(user, capability, targets)
        found[f"alerted {letter}"] = user in recipients.recipients_for(side.incident)
    return found


def test_an_earlier_none_takes_nothing_from_an_administrator(world):
    server = server_incident(world)
    late = late_admin(ADMIN_LINE)
    boss = world.admin
    for model in LISTS:
        assert ids(late, model) == ids(boss, model), model
    assert server.pk in ids(late, "monitoring.incident")[1]
    assert attention(late) == attention(boss)
    for incident in (world.a.incident, world.b.incident, server):
        assert late in recipients.recipients_for(incident)
        assert recipients.still_receives(late, incident)
    assert approvals.approval_context(late).is_administrator
    assert adoption.adopt_context(late).is_administrator
    assert rights(late, world) == rights(boss, world)


def test_without_the_line_the_stored_none_applies_again(world):
    late = late_admin(("developer", {"client": world.a.client}))
    before = rights(late, world)
    line = Grant.objects.create(user=late, role=Role.objects.get(key="administrator"))
    assert all(rights(late, world).values())
    line.delete()
    assert rights(late, world) == before
    assert not any(before.values())
    assert PersonCapability.objects.filter(user=late).count() == len(NONE)


@pytest.mark.parametrize("how", ["of a client", "ended", "without two-step sign-in"])
def test_any_other_administrator_line_is_as_before(world, how):
    late = person("late", **NONE)
    scope: dict[str, Any] = {
        "of a client": {"client": world.a.client},
        "ended": {"expires_at": timezone.now() - timedelta(hours=1)},
        "without two-step sign-in": {},
    }[how]
    if how == "without two-step sign-in":
        Authenticator.objects.filter(user=late).delete()  # the helper gives everyone the app
    Grant.objects.create(user=late, role=Role.objects.get(key="administrator"), **scope)
    assert not any(rights(late, world).values())
    assert late not in recipients.recipients_for(server_incident(world))
    assert not approvals.approval_context(late).is_administrator
    assert not adoption.adopt_context(late).is_administrator


def lines_of(grants: Any, users: list[User]) -> dict[int, Any]:
    """Each grant of `grants` with what the access reading has on that line, by the grant's ID."""
    reading = Reading([u.pk for u in users], grants)
    fields = ("pk", "user_id", "role__key", "client_id", "project_id", "environment_id")
    ids = {tuple(scope): pk for pk, *scope in grants.values_list(*fields)}
    return {
        ids[user, line.role, line.client, line.project, line.environment]: line
        for user, found in reading.lines.items()
        for line in found
    }


def counted(grants: Any, users: list[User], capability: str, levels: Any) -> set[int]:
    return {pk for pk, line in lines_of(grants, users).items() if line.counts(capability, levels)}


def test_only_the_unscoped_administrator_line_is_counted_anew(world):
    """Every permission, the four roles, each stored level or none, against the old filter."""
    a = world.a
    scopes = [{"client": a.client}, {"project": a.project}, {"environment": a.env}]
    users = []
    for role in ("administrator", "developer", "operations", "functional_consultant"):
        user = make_user(f"all-{role}")
        add_totp(user)
        for scope in scopes + ([{}] if role == "administrator" else []):
            Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope)
        users.append(user)
    grants = Grant.objects.filter(user__in=users)
    lines = list(grants.values_list("pk", "role_id", "client", "project", "environment"))
    unscoped = {pk for pk, _, *scope in lines if not any(scope)}
    assert len(unscoped) == 1
    seeded = {(row.role_id, row.capability): row.level for row in RoleCapability.objects.all()}
    wanted: tuple[frozenset[str] | None, ...] = (None, frozenset({"all"}), CAPABILITY_LEVELS)
    for capability in permission_files.catalogue().permissions:
        for stored in (None, "none", "request", "assigned", "all"):
            PersonCapability.objects.filter(user__in=users).delete()
            if stored:
                PersonCapability.objects.bulk_create(
                    PersonCapability(user=u, capability=capability, level=stored) for u in users
                )
            # the person's own level, else the role's; at the unscoped line the role's alone
            level = {
                pk: (None if pk in unscoped else stored) or seeded.get((role, capability))
                for pk, role, *_ in lines
            }
            for levels in wanted:
                expected = {
                    pk
                    for pk, had in level.items()
                    if (had in levels if levels else had not in (None, "none"))
                }
                now = counted(grants, users, capability, levels)
                assert now == expected, (capability, stored, levels)


def test_the_administrator_roles_own_level_still_counts(world):
    """The narrower reading: only the level set on the person is ignored, not the role's."""
    late = late_admin(ADMIN_LINE)
    role_line = RoleCapability.objects.filter(
        role__key="administrator", capability="approve_prod_change"
    )
    assert role_line.update(level="none") == 1
    targets = [{"type": "environment", "id": world.a.env.pk}]
    assert not has_capability(late, "approve_prod_change", targets)


def page_matches_the_query(user: User) -> None:
    """Each line of the page says what the access reading has on that line."""
    read = lines_of(Grant.objects.filter(user=user), [user])
    for row in person_permissions.permissions_of(user):
        for line in row["lines"]:
            found = read[line["grant"]].levels.get(row["capability"])
            assert line["effective_level"] == (found or "none"), row["capability"]


def test_the_page_of_an_administrator_shows_no_stored_none(world):
    late = late_admin(ADMIN_LINE, ("developer", {"client": world.a.client}))
    for row in person_permissions.permissions_of(late):
        assert (row["override"], row["differs"]) == ("none", False), row["capability"]
        admin, developer = row["lines"]
        assert admin["effective_level"] == admin["role_level"] == "all", row["capability"]
        assert developer["effective_level"] == "none", row["capability"]
    page_matches_the_query(late)
    reason = person_permissions.check_set_override(AuthorityContext.for_user(world.admin), late)
    assert reason == action_reasons.OVERRIDE_ADMINISTRATOR
    assert "applies again" not in reason
    Grant.objects.filter(user=late, role__key="administrator").delete()
    for row in person_permissions.permissions_of(late):
        assert (row["override"], row["differs"]) == ("none", True)
        assert row["lines"][0]["effective_level"] == "none"


@pytest.mark.parametrize("how", ["not active yet", "without two-step sign-in"])
def test_an_administrator_to_be_reads_as_one_and_has_no_right_yet(world, how):
    late = person("late", ADMIN_LINE, **NONE)
    if how == "not active yet":
        User.objects.filter(pk=late.pk).update(is_active=False)
        late.refresh_from_db()
    else:
        Authenticator.objects.filter(user=late).delete()  # the helper gives everyone the app
    page = person_permissions.permissions_of(late)
    for row in page:
        assert (row["override"], row["differs"]) == ("none", False), row["capability"]
        assert [line["effective_level"] for line in row["lines"]] == ["all"], row["capability"]
    page_matches_the_query(late)
    with pytest.raises(ValidationError) as refused:
        person_permissions.set_override(world.admin, late, "approve_prod_change", "none")
    assert refused.value.messages == [action_reasons.OVERRIDE_ADMINISTRATOR]
    assert set(late.capability_overrides.values_list("level", flat=True)) == {"none"}
    listed = services.with_administrator_flag(User.objects.filter(pk=late.pk)).get()
    assert listed.holds_administrator  # type: ignore[attr-defined]
    # only the page says so: no right until the line can be used
    assert not services.is_administrator(late)
    assert not services.administrator_grants().filter(user=late).exists()
    assert not AuthorityContext.for_user(late).is_administrator
    assert not any(rights(late, world).values())

    User.objects.filter(pk=late.pk).update(is_active=True)
    late.refresh_from_db()
    if how == "without two-step sign-in":
        add_totp(late)
    assert person_permissions.permissions_of(late) == page
    assert all(rights(late, world).values())


@pytest.mark.parametrize("how", ["of a client", "ended"])
def test_a_line_that_makes_no_administrator_leaves_the_stored_level(world, how):
    late = person("late", ("developer", {"client": world.a.client}), **NONE)
    scope: dict[str, Any] = {
        "of a client": {"client": world.a.client},
        "ended": {"expires_at": timezone.now() - timedelta(hours=1)},
    }[how]
    Grant.objects.create(user=late, role=Role.objects.get(key="administrator"), **scope)
    for row in person_permissions.permissions_of(late):
        assert (row["override"], row["differs"]) == ("none", True), row["capability"]
        assert {line["effective_level"] for line in row["lines"]} == {"none"}
    page_matches_the_query(late)
    person_permissions.set_override(world.admin, late, "view_logs", "all")


def test_the_roles_level_stands_once_in_the_access_query(django_assert_num_queries):
    with django_assert_num_queries(1) as read:
        Reading([], Grant.objects.all())
    assert read.captured_queries[0]["sql"].count('FROM "accounts_rolecapability"') == 1


def test_a_service_account_of_that_administrator_is_limited_by_its_own_lines_only(world):
    owner = late_admin(ADMIN_LINE)
    account = service_account(owner, world)
    reach = AuthorityContext.for_user(account, "view_inventory")
    assert reach.environment_ids == {world.a.env.pk}
    assert not reach.is_administrator


@pytest.mark.parametrize("by", ["client", "environment"])
def test_grouping_the_backups_is_not_a_server_error(world, by):
    boss = make_admin("grouper")
    answer = api_as(boss).get(f"{MODELS}/backup.backup/?group_by={by}")
    assert answer.status_code == 200
    assert len(answer.json()["results"]) == 2
