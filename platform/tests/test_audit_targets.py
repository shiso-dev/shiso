"""An audit entry names its target only to a person who may open it: a readable type, the object's
name and a link. A target that is gone, hidden or has no page stays text without a name."""

from types import SimpleNamespace
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.audit import services as audit
from base.audit.targets import describe
from base.tenancy.models import Client
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401
from fleet.tests.agents_helpers import make_operation

pytestmark = pytest.mark.django_db

LIST = "/api/v1/models/audit.auditevent/"


def seen_by(user: Any, *targets: Any) -> list[Any]:
    request = Request(APIRequestFactory().get(LIST))
    request.user = user
    events = [audit.record(None, "something.happened", target) for target in targets]
    found = describe(events, request)
    return [found.get((e.target_type, e.target_id)) for e in events]


@pytest.fixture
def consultant(world) -> Any:  # noqa: F811
    person = make_user("consultant")
    grant(person, "functional_consultant", client=world.a)
    return person


def test_a_person_with_a_grant_on_one_client_learns_nothing_about_another(consultant, world):  # noqa: F811
    own, other, own_env, other_env = seen_by(
        consultant, world.a, world.b, world.envs["A1-stg"], world.envs["B1-stg"]
    )
    assert own == {"name": "A", "href": f"/clients/{world.a.pk}"}
    env = world.envs["A1-stg"]
    assert own_env == {
        "name": "A1-stg", "context": env.project.name, "href": f"/environments/{env.pk}",
    }  # fmt: skip
    assert other is None and other_env is None


def test_administrator_only_records_stay_unnamed_for_everyone_else(consultant, users):  # noqa: F811
    from base.configuration.models import Setting
    from base.mail_server.models import MailServer

    server = MailServer.objects.create(name="Secret SMTP", host="smtp.example.com")
    targets = (server, Setting.objects.order_by("pk").first(), users["admin"])
    assert seen_by(consultant, *targets) == [None, None, None]


def test_the_audit_log_stays_closed_to_a_person_who_is_not_an_administrator(consultant):
    assert api_as(consultant).get(LIST).status_code == 403


def test_a_deleted_target_has_no_name(users):  # noqa: F811
    gone = Client.objects.create(name="Gone", slug="gone")
    target = ("tenancy.client", str(gone.pk))
    gone.delete()
    assert seen_by(users["admin"], target) == [None]


def test_targets_with_no_page_or_no_record_are_plain_text(users):  # noqa: F811
    odd = [
        ("accounts.apitoken", "1"),  # a model without a page
        ("list", "audit.AuditEvent"),
        ("endpoint", "some-view"),
        ("user", ""),
        ("accounts.user", ""),  # a denial names no record
        ("tenancy.client", "not-a-number"),
        ("gone_module.thing", "4"),
    ]
    assert seen_by(users["admin"], *odd) == [None] * len(odd)


def test_the_list_gives_a_readable_type_the_name_and_the_link(users, world):  # noqa: F811
    admin = users["admin"]
    operation = make_operation()
    wanted = {
        audit.record(admin, "client.created", world.a).pk: (
            "Client",
            [{"name": "A", "href": f"/clients/{world.a.pk}"}],
        ),
        audit.record(admin, "person.updated", admin).pk: (
            "Person",
            [{"name": "admin", "href": f"/access/{admin.pk}"}],
        ),
        audit.record(admin, "host.created", ("agents.host", "999999")).pk: (
            "Server",
            [{"name": "999999"}],
        ),
        audit.record(admin, "api_token.revoked", ("accounts.apitoken", "9")).pk: (
            "Api token",
            [{"name": "9"}],
        ),
        audit.record(admin, "list.exported", ("list", "tenancy.Client")).pk: (
            "list",
            [{"name": "tenancy.Client"}],
        ),
        audit.record(admin, "invitation.created", ("user", "")).pk: ("user", None),
    }
    started = audit.record(admin, "operation.created", operation)
    rows = {r["id"]: r for r in api_as(admin).get(LIST).json()["results"]}
    for pk, (label, target) in wanted.items():
        assert (rows[pk]["target_type_label"], rows[pk]["target"]) == (label, target), pk
    assert rows[started.pk]["target_type_label"] == "Operation"
    assert rows[started.pk]["target"][0]["href"] == f"/operations/{operation.pk}"
    detail = api_as(admin).get(f"{LIST}{started.pk}").json()
    assert detail["target"] == rows[started.pk]["target"]


def make_rows(n: int, admin: Any, world: SimpleNamespace) -> None:
    for i in range(n):
        client = Client.objects.create(name=f"Q{n}-{i}", slug=f"q{n}-{i}")
        audit.record(admin, "client.created", client)
        audit.record(admin, "person.updated", make_user(f"q{n}-{i}"))
        audit.record(admin, "operation.created", make_operation())
        audit.record(admin, "client.created", ("tenancy.client", f"{900000 + n * 100 + i}"))


def queries(admin: Any) -> int:
    api = api_as(admin)
    with CaptureQueriesContext(connection) as found:
        assert api.get(LIST).status_code == 200
    # The pager's own queries on the log follow the number of pages, not of rows.
    return sum('FROM "audit_auditevent"' not in q["sql"] for q in found.captured_queries)


def test_the_list_asks_no_query_for_each_row(users, world):  # noqa: F811
    admin = users["admin"]
    make_rows(1, admin, world)
    queries(admin)  # caches that fill on the first request
    one = queries(admin)
    make_rows(9, admin, world)
    assert queries(admin) == one


def test_the_key_shiso_made_for_itself_is_not_named_even_to_an_administrator(users):  # noqa: F811
    from base.vault import services as vault
    from base.vault.models import Secret

    own = Secret.objects.filter(name__startswith=vault.RESERVED).first() or vault.store(
        None, f"{vault.RESERVED}test.key", "x"
    )
    assert seen_by(users["admin"], own) == [None]


def test_two_models_in_one_request_are_each_read_with_their_own_capability(consultant):
    from base.view_engine.model_api import DeclaredModelViewSet

    request = Request(APIRequestFactory().get(LIST))
    request.user = consultant
    seen = []
    for capability in ("view_inventory", "approve_prod_change", "view_inventory"):
        view = DeclaredModelViewSet()
        view.request, view.api = request, SimpleNamespace(capability=capability)  # type: ignore[assignment]
        seen.append(view.authority)
    assert seen[0] is seen[2]
    assert seen[0].client_ids and not seen[1].client_ids
