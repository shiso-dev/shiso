# mypy: allow-untyped-calls
"""Who can be told about a record, asked for many people at once: the same answer as one by one,
in the same number of queries however many they are."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.accounts.authority import AuthorityContext
from base.accounts.models import Grant, PersonCapability, Role, User
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user, require_mfa_for
from base.tracking import track
from fleet.agents.models import Host
from mail import access
from tests import chatter_world as cw
from tests import rules_world

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    return cw.build()


def grant(name, role, **scope):
    person = make_user(name)
    Grant.objects.create(user=person, role=Role.objects.get(key=role), **scope)
    return person


def crowd(world, wave):
    """People of every kind of scope, right and end of a right; each wave has its own client."""
    client = Client.objects.create(name=f"Own {wave}", slug=f"own-{wave}")
    project = Project.objects.create(client=world.a.client, name=f"Own {wave}")
    env = Environment.objects.create(
        project=project, client=world.a.client, name=f"Own {wave}", kind="staging"
    )
    for row in (client, project, env):
        track(row, world.admin)
    a, b, past = world.a, world.b, timezone.now() - timedelta(minutes=1)
    make_admin(f"admin{wave}")
    grant(f"admin-without-totp{wave}", "administrator")
    grant(f"no-scope{wave}", "developer")
    make_user(f"nothing{wave}")
    grant(f"own-client{wave}", "developer", client=client)
    grant(f"client{wave}", "functional_consultant", client=a.client)
    grant(f"project{wave}", "developer", project=a.project)
    grant(f"own-project{wave}", "developer", project=project)
    grant(f"environment{wave}", "developer", environment=a.env)
    grant(f"own-environment{wave}", "developer", environment=env)
    grant(f"ended{wave}", "developer", client=a.client, expires_at=past)
    both = grant(f"both{wave}", "developer", environment=a.env)
    Grant.objects.create(user=both, role=Role.objects.get(key="developer"), client=b.client)
    without = grant(f"without-inventory{wave}", "developer", client=a.client)
    PersonCapability.objects.create(user=without, capability="view_inventory", level="none")
    servers = grant(f"servers{wave}", "developer", client=b.client)
    PersonCapability.objects.create(user=servers, capability="discover_hosts", level="all")
    needs = grant(f"needs-totp{wave}", "functional_consultant", client=a.client)
    User.objects.filter(pk=needs.pk).update(first_name="Needs")


def records(world):
    host = Host.objects.create(name="h1", created_by=world.admin)
    track(host, world.admin)
    a = world.a
    of = rules_world.operation
    return [
        world.ann, Role.objects.get(key="developer"), a.client, a.project, a.env, host,
        of("no-target", world.admin),
        of("on-a-client", world.admin, {"target_client": a.client, "client": a.client}),
        of("on-an-env", world.admin, {"target_environment": a.env, "client": a.client}),
        of("on-a-server", world.admin, {"target_host": host}),
        cw.incident(a.env, world.admin),
    ]  # fmt: skip


@pytest.mark.parametrize("required", ["administrator", "administrator,developer"])
def test_many_people_get_the_answer_each_gets_alone(world, required):
    require_mfa_for(*required.split(","))
    crowd(world, 1)
    asked = list(access.people())
    answers = set()
    made = records(world)
    for record in made if required == "administrator" else made[2:5]:
        api, key = access.chatter_api(record._meta.label), str(record.pk)
        alone = [p.username for p in asked if access.readable(api, p, key) is not None]
        assert [p.username for p in access.readers(api, key)] == alone, record
        some = asked[::3]
        among = access.readers(api, key, [p.pk for p in some])
        assert among == [p for p in some if p.username in alone], record
        answers.add(tuple(alone))
    assert all(0 < len(a) < len(asked) for a in answers)  # some may, some may not


@pytest.mark.parametrize("capability", [None, "view_inventory", "discover_hosts"])
def test_the_rights_of_many_people_are_those_of_each(world, capability):
    crowd(world, 1)
    asked = list(access.people())
    many = AuthorityContext.for_people(asked, capability)
    assert set(many) == {p.pk for p in asked}
    for person in asked:
        alone = AuthorityContext.for_user(person, capability)
        assert many[person.pk] == alone, person
        assert many[person.pk].ranks == alone.ranks, person


def test_a_service_account_gets_no_right_among_people(world):
    from base.accounts import services

    account = services.create_service_account(world.admin, world.admin, "robot")
    Grant.objects.create(
        user=account, role=Role.objects.get(key="developer"), client=world.a.client
    )
    held = AuthorityContext.for_people([account, world.ann], None)
    assert held[account.pk] == AuthorityContext(user_id=account.pk)
    assert held[world.ann.pk].client_ids


def test_a_wrong_id_reaches_nobody(world):
    for label, key in (("tenancy.environment", "x"), ("operations.operation", "1")):
        assert access.readers(access.chatter_api(label), key) == []
    assert access.readers(access.chatter_api("tenancy.environment"), "987654") == []
    assert access.readers(access.chatter_api("tenancy.environment"), str(world.a.env.pk), []) == []


def test_many_people_cost_as_many_queries_as_few(world):
    made = {r._meta.label: r for r in records(world)}
    assert len(made) == 8  # every model with a chatter

    def cost(ask):
        with CaptureQueriesContext(connection) as seen:
            ask()
        return len(seen)

    def costs():
        ids = [p.pk for p in access.people()]
        found = {
            label: cost(lambda r=r: access.readers(access.chatter_api(r._meta.label), str(r.pk)))
            for label, r in made.items()
        }
        env = world.a.env
        found["list"] = cost(lambda: api_as(world.admin).get(cw.url(env, "mentions")))
        found["post"] = cost(lambda: cw.post(world.admin, env, mentions=ids))
        return found

    crowd(world, 1)
    costs()  # what is read once and kept
    few = costs()
    crowd(world, 2)
    assert costs() == few
    assert max(few[label] for label in made) <= 5
