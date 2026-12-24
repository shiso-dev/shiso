"""The chatter of a resource. Several clients can meet on one server, so notes and tracked changes
are open only to people who reach every client the resource serves or ever served; a PostgreSQL
server, a web proxy and a filestore belong to nobody alone and are for administrators."""

from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from base.accounts.models import Grant, Role
from base.tests.discovery_access_helpers import set_developer_level
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tracking import track
from discovery.adoption import change_resource
from discovery.models import Relation, Resource
from discovery.models.place_name import PlaceName
from discovery.tests.discovery_adoption_helpers import Ctx, scan
from fleet.tests.agents_helpers import make_host
from mail.models import Message, TrackingValue
from monitoring.tests.test_logs_security import Server
from monitoring.tests.test_proxy_users import found
from monitoring.tests.test_proxy_users import scan as scan_server
from tests import chatter_world as cw

pytestmark = pytest.mark.django_db
PARTS = ("messages", "followers", "mentions", "attachments")


@pytest.fixture
def world() -> Any:
    return cw.build()


@pytest.fixture
def server(world) -> Any:
    s: Any = Server()
    s.db = s.database(world.a.env)
    s.service = s.runtime("a.service", s.db)
    return s


def may(user: Any, record: Any) -> bool:
    """Whether the chatter is open, asked in every way there is; the answers never differ."""
    record = Resource.objects.get(pk=record.pk)
    api = api_as(user)
    codes = {api.get(cw.url(record, part)).status_code for part in PARTS}
    page = api.get(f"/api/v1/models/discovery.resource/{record.pk}")
    shown = page.status_code == 200 and page.json()["has_chatter"]
    posted = cw.post(user, record).status_code
    assert (codes, posted) == (({200}, 201) if shown else ({404}, 404))
    return bool(shown)


def move(database: Resource, env: Any, by: Any) -> None:
    change_resource(by, database.pk, "edit", {"environment": env.pk})


def clear(by: Any, record: Any) -> int:
    count = {"count": cw.entries(record).count()}
    return int(api_as(by).post(cw.action_url(record), count, format="json").status_code)


def may_clear(person: Any) -> None:
    """The right that the permissions screen offers beside "administrator", for their client."""
    role = cw.role("clearer", "mail_clear_history", "view_inventory")
    client = Grant.objects.get(user=person).client
    Grant.objects.create(user=person, role=role, client=client)


def test_people_of_the_client_write_on_its_service_and_database(world, server):
    for record in (server.service, server.db):
        assert may(world.ann, record) and may(world.amy, record) and may(world.admin, record)
        assert not may(world.bob, record)
        api = api_as(world.ann)
        named = {p["username"] for p in api.get(cw.url(record, "mentions")).json()}
        assert "amy" in named and "bob" not in named


def test_a_service_of_two_clients_is_for_administrators(world, server):
    both = server.runtime(
        "both.service", server.database(world.a.env), server.database(world.b.env)
    )
    for person in (world.ann, world.bob):  # each sees the service, with their own database only
        page = api_as(person).get(f"/api/v1/models/discovery.resource/{both.pk}")
        assert page.status_code == 200
        assert not may(person, both)
    assert may(world.admin, both)


def test_a_service_nobody_can_tell_whose_it_is_is_for_administrators(world, server):
    server.service.status = {"mixed": True}
    server.service.save()
    track(server.service, None)
    assert not may(world.ann, server.service) and may(world.admin, server.service)


def test_after_a_database_went_to_client_b_nobody_of_either_reads_the_old_notes(world, server):
    assert may(world.ann, server.service)
    move(server.db, world.b.env, world.admin)
    for record in (server.db, server.service):
        assert not may(world.ann, record) and not may(world.bob, record)
        assert may(world.admin, record)


def test_what_a_person_wrote_is_not_told_to_somebody_of_client_b_later(world, server):
    follow = {"person": world.amy.pk}
    assert api_as(world.admin).post(
        cw.url(server.service, "followers"), follow, format="json"
    ).status_code in {200, 201}
    move(server.db, world.b.env, world.admin)
    sent = cw.post(world.admin, server.service, "about client B")
    assert sent.status_code == 201 and "amy" not in cw.notified(sent.json()["id"])


@pytest.mark.parametrize("kind", ["postgres_server", "route", "filestore"])
def test_what_belongs_to_the_whole_server_is_for_administrators(world, server, kind):
    record = Resource.objects.filter(kind=kind).first() or server.res(kind, "x")
    finder = make_user("finder")
    Grant.objects.create(user=finder, role=Role.objects.get(key="developer"), client=world.a.client)
    set_developer_level("all")  # opens the page of everything on a server
    assert api_as(finder).get(f"/api/v1/models/discovery.resource/{record.pk}").status_code == 200
    assert not may(finder, record) and may(world.admin, record)


def messages() -> list[tuple[str, str, str]]:
    rows = Message.objects.filter(model="discovery.resource").order_by("pk")
    return [(m.record_id, m.body, m.author.username if m.author else "") for m in rows]


def test_a_scan_that_finds_the_same_again_writes_nothing():
    ctx = Ctx()
    first = messages()
    assert first and {body for _, body, _ in first} == {"Created"}
    scan(ctx.host)
    assert messages() == first


def test_adoption_is_written_down_with_the_person_and_a_scan_as_shiso():
    ctx = Ctx()
    runtime = Resource.objects.filter(kind="runtime", state="candidate").first()
    assert runtime is not None
    before = len(messages())
    done = ctx.post(ctx.admin_api, runtime, "accept")
    assert done.status_code == 200, done.content
    ((_, body, author),) = [m for m in messages()[before:] if m[0] == str(runtime.pk)]
    assert (body, author) == ("Changed: state", "boss")
    (value,) = TrackingValue.objects.filter(message__record_id=str(runtime.pk), field="state")
    assert (value.old, value.new) == ("candidate", "adopted")
    assert ctx.admin.username not in {a for _, _, a in messages()[:before]}


def test_an_environment_is_written_down_when_a_database_is_adopted():
    ctx = Ctx()
    database = Resource.objects.filter(kind="database", state="candidate").first()
    assert database is not None
    done = ctx.post(ctx.admin_api, database, "accept", {"environment": ctx.env_a.pk})
    assert done.status_code == 200, done.content
    changed = TrackingValue.objects.filter(message__record_id=str(database.pk))
    assert {(v.field, v.new) for v in changed} == {
        ("state", "adopted"), ("environment", ctx.env_a.pk),
    }  # fmt: skip


def test_the_form_ends_with_the_chatter_and_can_clear_it(world, server):
    form = api_as(world.admin).get("/api/v1/views/discovery.Resource").json()["form"]
    assert form["children"][-1]["type"] == "chatter"
    buttons = [n.get("action") for n in form["children"][0]["children"]]
    assert "clear_history" in buttons


# ------------------------------------------------------------- clearing one record opens no other
def written(world, server) -> str:
    """Ann of client A writes on the service, with a file; the answer is the file's address."""
    file = SimpleUploadedFile("a.txt", b"SECRET OF A")
    sent = cw.post(world.ann, server.service, "SECRET OF A", files=[file])
    assert sent.status_code == 201, sent.content
    return f"/api/v1/mail/attachments/{sent.json()['attachments'][0]['id']}/download"


def test_clearing_a_moved_database_does_not_open_the_notes_on_its_service(world, server):
    file = written(world, server)
    move(server.db, world.b.env, world.admin)
    assert clear(world.admin, server.db) == 200
    assert may(world.bob, server.db)
    assert not may(world.bob, server.service)
    assert api_as(world.bob).get(file).status_code == 404
    assert clear(world.admin, server.service) == 200  # this one opens the service
    assert may(world.bob, server.service) and api_as(world.bob).get(file).status_code == 404


def test_a_database_that_was_released_in_between_is_remembered_too(world, server):
    file = written(world, server)
    change_resource(world.admin, server.db.pk, "unadopt", {})
    change_resource(world.admin, server.db.pk, "accept", {"environment": world.b.env.pk})
    assert clear(world.admin, server.db) == 200
    assert may(world.bob, server.db) and not may(world.bob, server.service)
    assert api_as(world.bob).get(file).status_code == 404


@pytest.mark.parametrize("to", ["a", "b"])
def test_a_service_that_comes_back_for_client_b_keeps_the_notes_of_a_closed(world, server, to):
    """It was stopped and no longer listed when its database was assigned, to B or to A again."""
    file = written(world, server)
    server.runtime("other.service", server.db)
    Resource.objects.filter(pk=server.service.pk).update(status={"unlisted": True})
    move(server.db, getattr(world, to).env, world.admin)
    kinds = server.service.relations_out.exclude(kind="uses_server").values_list("kind", flat=True)
    assert set(kinds) == {"served"}
    Resource.objects.filter(pk=server.service.pk).update(status={})
    Relation.objects.create(
        kind="serves", source=server.service, target=server.database(world.b.env), basis="t",
        last_scan=server.scan,
    )  # fmt: skip
    assert not may(world.bob, server.service)
    assert api_as(world.bob).get(file).status_code == 404
    move(server.db, world.b.env, world.admin)  # and the link to a service that left counts too
    assert clear(world.admin, server.db) == 200
    assert not may(world.bob, server.service)


# ---------------------------------------------------- who may not read all of it may not clear it
def test_nobody_clears_notes_they_may_not_read(world, server):
    may_clear(world.bob)
    shared = server.runtime(
        "both.service", server.database(world.a.env), server.database(world.b.env)
    )
    files = server.res("filestore", "files")
    mine = server.database(world.b.env)
    Relation.objects.create(
        kind="stored_in", source=mine, target=files, basis="t", last_scan=server.scan
    )
    move(server.db, world.b.env, world.admin)
    for record in (shared, files, server.db, server.service):
        assert cw.post(world.admin, record, "for administrators").status_code == 201
        before = cw.entries(record).count()
        assert clear(world.bob, record) == 403, record
        wrong = api_as(world.bob).post(cw.action_url(record), {"count": 0}, format="json")
        assert wrong.status_code == 403 and "count" not in wrong.json(), record
        assert cw.entries(record).count() == before, record
    assert clear(world.bob, mine) == 200  # all of these are theirs to read


def test_the_bell_shows_no_note_that_the_record_keeps_closed(world, server):
    sent = cw.post(world.admin, server.service, "about A", "note", mentions=[world.ann.pk])
    assert sent.status_code == 201 and "ann" in cw.notified(sent.json()["id"])

    def bell() -> int:
        return int(api_as(world.ann).get("/api/v1/models/mail.notification/").json()["count"])

    assert bell() == 1
    Relation.objects.create(
        kind="serves", source=server.service, target=server.database(world.b.env), basis="t",
        last_scan=server.scan,
    )  # fmt: skip
    assert api_as(world.ann).get(
        f"/api/v1/models/discovery.resource/{server.service.pk}"
    ).status_code == 200  # fmt: skip
    assert not may(world.ann, server.service) and bell() == 0


def test_the_next_client_does_not_see_who_followed_for_the_former_one(world, server):
    follow = {"person": world.ann.pk}
    at = cw.url(server.db, "followers")
    assert api_as(world.admin).post(at, follow, format="json").status_code == 201
    move(server.db, world.b.env, world.admin)
    assert clear(world.admin, server.db) == 200
    assert may(world.bob, server.db)  # and Bob follows what he writes on

    def names(person: Any) -> set[str]:
        return {f["username"] for f in api_as(person).get(at).json()["results"]}

    assert "ann" not in names(world.bob) and "bob" in names(world.bob)
    assert "ann" in names(world.admin)  # who manages them can still remove her


def test_a_service_nobody_adopted_that_comes_and_goes_writes_no_history():
    host = make_host()
    scan_server(host, found())
    one = Resource.objects.get(kind="runtime", state="candidate")
    before = messages()
    for _ in range(3):
        scan_server(host, found(odoos=()))
        assert Resource.objects.get(pk=one.pk).state == "gone"
        scan_server(host, found())
        assert Resource.objects.get(pk=one.pk).state == "candidate"
    assert messages() == before


def test_a_database_that_may_be_client_b_s_is_closed_to_client_a(world, server):
    """Two servers name a database by one private address; B has the one, nobody the other."""
    name = PlaceName.objects.create(text="db.lan:5432/odoo")
    server.res("database", "theirs", environment=world.b.env, place_name=name)
    loose = server.res("database", "loose", state="candidate", place_name=name)
    page = f"/api/v1/models/discovery.resource/{loose.pk}"
    assert api_as(world.ann).get(page).status_code == 404 and not may(world.ann, loose)
    operations = f"/api/v1/models/operations.operation/?resource={loose.pk}"
    assert not api_as(world.ann).get(operations).json().get("count")
    log = f"/api/v1/monitoring/logs/sources/?subject=resource:{loose.pk}"
    assert api_as(world.ann).get(log).status_code == 404
