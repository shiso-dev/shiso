"""Where a person reaches and what they may do are two questions: `everywhere` comes from the
place of an access line, `holds` from the stored levels, for administrators too."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from allauth.mfa.models import Authenticator
from django.utils import timezone

from base.accounts import services
from base.accounts.authority import AuthorityContext, covers_targets
from base.accounts.models import Grant, PersonCapability, Role, RoleCapability, User
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.view_engine import access
from discovery import adoption, resource_fields, visibility
from discovery.models import Resource
from fleet.operations.services import _resolve_targets
from mail import clear_history
from source.models import Repository


def context(user: User, permission: str | None = None) -> AuthorityContext:
    return AuthorityContext.for_user(user, permission)


def take_from_administrator(permission: str, level: str = "") -> None:
    """The stored level of the role Administrator, removed or lowered."""
    rows = RoleCapability.objects.filter(role__key="administrator", capability=permission)
    assert rows.exists()
    rows.update(level=level) if level else rows.delete()


def service_account(owner: User, *lines: tuple[str, dict[str, Any]]) -> User:
    user = User.objects.create(username="bot", is_service_account=True, service_account_owner=owner)
    for role, scope in lines:
        grant(user, role, **scope)
    return user


def unplaced_developer(name: str) -> User:
    user = make_user(name)
    grant(user, "developer")  # no place, and not "only what they add"
    return user


# --- everywhere -------------------------------------------------------------------------------


@pytest.mark.django_db
def test_an_administrator_line_on_everything_is_everywhere(world):  # noqa: F811
    admin = make_admin("boss")
    assert context(admin).everywhere is True
    assert context(admin, "manage_source").everywhere is True
    assert AuthorityContext.for_people([admin])[admin.pk].everywhere is True
    assert context(services.system_actor()).everywhere is True


@pytest.mark.django_db
def test_no_other_line_is_everywhere(world):  # noqa: F811
    client = make_user("client")
    grant(client, "developer", client=world.a)
    added = make_user("added")
    grant(added, "developer", only_added=True)
    added_admin = make_user("added-admin")
    grant(added_admin, "administrator", only_added=True)
    placed_admin = make_user("placed")
    grant(placed_admin, "administrator", client=world.a)
    ended = make_user("ended")
    grant(ended, "administrator", expires_at=timezone.now() - timedelta(days=1))
    no_two_step = make_admin("nomfa")
    Authenticator.objects.filter(user=no_two_step).delete()
    bot = service_account(make_admin("owner"), ("developer", {"client": world.a}))
    others = (
        client,
        added,
        added_admin,
        placed_admin,
        ended,
        no_two_step,
        unplaced_developer("none"),
        bot,
    )
    for user in (*others, make_user("nobody")):
        assert context(user).everywhere is False, user.username
        assert context(user, "view_inventory").everywhere is False, user.username


@pytest.mark.django_db
def test_a_line_that_does_not_hold_the_permission_is_not_everywhere_for_it(world):  # noqa: F811
    admin = make_admin("boss")
    take_from_administrator("manage_source")
    assert context(admin, "manage_source").everywhere is False
    assert context(admin).everywhere is True


# --- holds reads the levels -------------------------------------------------------------------


@pytest.mark.django_db
def test_an_administrator_holds_nothing_without_a_stored_level(world):  # noqa: F811
    admin = make_admin("boss")
    take_from_administrator("view_logs")
    assert context(admin).holds("view_logs", "all") is False
    assert context(admin).holds("view_logs", "assigned") is False
    assert context(admin).holds("manage_source", "all") is True
    assert access.who_passes("view_logs", "assigned", context(admin)) is False


@pytest.mark.django_db
def test_an_administrator_holds_the_stored_level_and_no_higher(world):  # noqa: F811
    admin = make_admin("boss")
    take_from_administrator("manage_source", "assigned")
    assert context(admin).holds("manage_source", "assigned") is True
    assert context(admin).holds("manage_source", "all") is False


@pytest.mark.django_db
def test_the_system_actor_holds_everything_whatever_is_stored(world):  # noqa: F811
    take_from_administrator("view_logs")
    assert context(services.system_actor()).holds("view_logs", "all") is True


@pytest.mark.django_db
def test_a_level_set_on_an_administrator_stays_ignored_on_that_line(world):  # noqa: F811
    admin = make_admin("boss")
    PersonCapability.objects.create(user=admin, capability="view_logs", level="none")
    assert context(admin).holds("view_logs", "all") is True


@pytest.mark.django_db
def test_a_service_account_holds_no_more_than_its_administrator_owner(world):  # noqa: F811
    owner = make_admin("owner")
    bot = service_account(owner, ("developer", {"client": world.a}))
    assert context(bot).holds("manage_source", "assigned") is True
    take_from_administrator("manage_source")
    assert context(bot).holds("manage_source", "assigned") is False
    assert context(bot).client_ids == {world.a.pk}


@pytest.mark.django_db
def test_an_administrator_without_the_permission_cannot_change_a_repository(world):  # noqa: F811
    admin = make_admin("boss")
    repository = Repository.objects.create(
        project=world.a1, address="git@git.example.com:acme/x.git", host="git.example.com", path="x"
    )
    url = f"/api/v1/models/source.repository/{repository.pk}"
    take_from_administrator("manage_source")
    assert api_as(admin).patch(url, {"use": "submodule"}, format="json").status_code == 403
    assert api_as(admin).get(url).json()["actions"]["edit"]["allowed"] is False


@pytest.mark.django_db
def test_an_administrator_without_the_permission_cannot_clear_a_history(world):  # noqa: F811
    admin = make_admin("boss")
    assert clear_history.check(context(admin), world.a) is None
    take_from_administrator("mail_clear_history")
    assert clear_history.check(context(admin), world.a) is not None


@pytest.mark.django_db
def test_the_word_administrator_keeps_its_meaning(world):  # noqa: F811
    admin = make_admin("boss")
    take_from_administrator("view_logs")
    assert context(admin).is_administrator is True
    assert context(services.system_actor()).is_administrator is True
    client = make_user("client")
    grant(client, "administrator", client=world.a)
    assert context(client).is_administrator is False
    Grant.objects.filter(user=admin).update(role=Role.objects.get(key="developer"))
    assert context(admin).is_administrator is False


# --- View projects: the engine and the page say the same ---------------------------------------


@pytest.mark.django_db
def test_a_persons_page_says_what_does_not_count_without_view_projects(world):  # noqa: F811
    """A level that needs a place gives nothing on a line that views no projects, and the page says
    so; what belongs to no client (servers) counts there."""
    user = make_user("dev")
    grant(user, "developer", client=world.a)
    own = {
        "view_inventory": "none",
        "add_servers": "all",
        "discover_hosts": "all",
        "receive_alerts": "assigned",
    }
    for capability, level in own.items():
        PersonCapability.objects.create(user=user, capability=capability, level=level)
    response = api_as(make_admin("boss")).get(f"/api/v1/models/accounts.user/{user.pk}")
    lines = {row["capability"]: row["lines"][0] for row in response.json()["permissions"]}
    for capability in ("manage_source", "view_logs", "receive_alerts"):
        assert context(user, capability).granted_client_ids == frozenset(), capability
        assert lines[capability]["effective_level"] == "none", capability
        assert lines[capability]["reason"] == "Does not count without View projects.", capability
    for capability in ("add_servers", "discover_hosts"):
        assert context(user).holds(capability, "all") is True
        assert lines[capability]["effective_level"] == "all", capability
        assert "reason" not in lines[capability], capability


# --- what reaches everything asks `everywhere` -------------------------------------------------


def reaching_all() -> AuthorityContext:
    """Everywhere, and not an administrator: what a check of the place has to go by."""
    return AuthorityContext(user_id=1, everywhere=True)


def test_a_rule_or_menu_entry_can_name_everywhere():
    assert access.who_of("everywhere", "test") == (("everywhere", ""),)
    assert access.who_passes("everywhere", "", reaching_all()) is True
    assert access.who_passes("everywhere", "", AuthorityContext(user_id=1)) is False
    assert access.who_passes("everywhere", "", AuthorityContext(user_id=None)) is False


OF_A_CLIENT = (
    "backup.Backup", "tenancy.Client", "tenancy.Environment", "tenancy.Project",
    "discovery.Candidate", "discovery.DriftProposal", "discovery.Relation", "discovery.Resource",
    "operations.Operation", "monitoring.Incident", "source.Branch", "source.Commit",
    "source.EnvironmentBranch", "source.Repository",
)  # fmt: skip


@pytest.mark.parametrize("model", OF_A_CLIENT)
def test_the_records_of_clients_all_show_to_who_is_everywhere(model):
    rules = access.load()
    both = AuthorityContext(user_id=1, is_administrator=True, everywhere=True)
    assert str(rules.scoped(model, reaching_all()).query) == str(rules.scoped(model, both).query)
    one = frozenset({1})  # with something to reach: a query that matches nothing has no SQL
    someone = AuthorityContext(
        user_id=1, client_ids=one, project_ids=one, environment_ids=one,
        granted_client_ids=one, granted_project_ids=one,
    )  # fmt: skip
    assert str(rules.scoped(model, someone).query) != str(rules.scoped(model, both).query)


def test_being_everywhere_covers_every_target():
    for kind in ("client", "project", "environment", "host"):
        assert covers_targets(reaching_all(), [{"type": kind, "id": 1}]) is True


def test_who_is_everywhere_sees_every_part_of_a_found_item():
    ctx = reaching_all()
    members = [{"environment": 7}]
    runtime = Resource(
        kind=Resource.Kind.RUNTIME,
        attributes={"db_name": "x"},
        derived={"members": members, "databases": []},
        environment_id=7,
    )
    assert visibility.attributes_for(ctx, runtime) == {"db_name": "x"}
    assert visibility.members_for(ctx, runtime) == members
    assert visibility.derived_for(ctx, runtime) == runtime.derived
    assert resource_fields._seen_environment(ctx, cast(Any, SimpleNamespace(environment_id=7))) == 7
    assert adoption.may_adopt(ctx) is True
    assert cast(Any, runtime).chatter_open_to(ctx) is True


@pytest.mark.django_db
def test_who_is_everywhere_may_start_operations_on_any_target(world):  # noqa: F811
    targets = [{"type": "client", "id": world.b.pk}, {"type": "project", "id": world.a1.pk}]
    rows = _resolve_targets(reaching_all(), targets)
    assert {row.client_id for row in rows} == {world.a.pk, world.b.pk}


@pytest.mark.parametrize(
    ("path", "fields"),
    [("monitoring/views/agents_host_views.xml", 1), ("discovery/extensions.py", 2)],
)
def test_what_shows_the_clients_of_a_server_asks_for_everywhere(path, fields):
    from pathlib import Path

    text = (Path(__file__).parents[1] / path).read_text(encoding="utf-8")
    assert text.count('groups="everywhere"') == fields
