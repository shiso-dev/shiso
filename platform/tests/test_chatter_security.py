# mypy: allow-untyped-calls
"""The chatter's security matrix: who may read, post, mention, follow, download and clear."""

import io
import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from base.accounts import services
from base.accounts.models import Grant, PersonCapability, Role
from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tracking import track
from tests import chatter_world as cw
from tests import rules_world

pytestmark = pytest.mark.django_db
CLEAR = "mail_clear_history"
MB = 1024 * 1024


@pytest.fixture(autouse=True)
def filestore(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "filestore")
    return tmp_path / "filestore"


@pytest.fixture
def world():
    return cw.build()


def stored(filestore):
    return [p for p in filestore.rglob("*") if p.is_file()]


def upload(user, record, name, content, **extra):
    return cw.post(user, record, files=[SimpleUploadedFile(name, content)], **extra)


def one_mb():
    from base.configuration.models import Setting
    from base.configuration.values import forget

    Setting.objects.filter(key="mail.attachment_max_mb").update(value="1")
    forget()


def session(user):
    """A real browser session, with its CSRF check (`api_as` skips it)."""
    api = APIClient(enforce_csrf_checks=True)
    api.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
    api.cookies["csrftoken"] = "a" * 32
    api.credentials(HTTP_X_CSRFTOKEN="a" * 32)
    return api


def robot(world, *capabilities):
    account = services.create_service_account(world.admin, world.admin, "robot")
    role = cw.role("robots", "view_inventory", *capabilities)
    Grant.objects.create(user=account, role=role, client=world.a.client)
    _, raw = services.issue_api_token(world.admin, account)
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    return api


def one_environment(world, role=None):
    person = make_user("one-environment")
    role = role or Role.objects.get(key="developer")
    Grant.objects.create(user=person, role=role, environment=world.a.env)
    return person


# 1. another client's record answers 404 on every route
def test_another_clients_chatter_is_not_found(world):
    env = world.b.env
    sent = upload(world.bob, env, "a.png", cw.PNG)
    assert sent.status_code == 201, sent.content
    message, attachment = sent.json()["id"], sent.json()["attachments"][0]["id"]
    ann = api_as(world.ann)
    for part in ("messages", "followers", "mentions", "attachments"):
        assert ann.get(cw.url(env, part)).status_code == 404, part
    for kind in ("message", "note"):
        assert cw.post(world.ann, env, kind=kind).status_code == 404
    for body in ({"body": "x"}, {}):  # a wrong body too: the record is looked up first
        assert ann.patch(cw.message_url(message), body, format="json").status_code == 404
    assert ann.delete(cw.message_url(message)).status_code == 404
    for verb in ("download", "preview"):
        assert ann.get(f"/api/v1/mail/attachments/{attachment}/{verb}").status_code == 404
        assert (
            api_as(world.bob).get(f"/api/v1/mail/attachments/{attachment}/{verb}").status_code
            == 200
        )
    assert ann.post(cw.url(env, "followers"), {}, format="json").status_code == 404
    assert (
        ann.patch(cw.url(env, "followers") + f"{world.ann.pk}/", {}, format="json").status_code
        == 404
    )
    assert ann.delete(cw.url(env, "followers") + f"{world.bob.pk}/").status_code == 404
    assert ann.post(cw.action_url(env), {"count": 1}, format="json").status_code == 404


def test_a_person_loses_their_own_message_with_the_record(world):
    message = cw.post(world.ann, world.a.env).json()["id"]
    Grant.objects.filter(user=world.ann).delete()
    ann = api_as(world.ann)
    assert ann.patch(cw.message_url(message), {"body": "x"}, format="json").status_code == 404
    assert ann.delete(cw.message_url(message)).status_code == 404


def test_the_chatter_needs_a_signed_in_person(world):
    from rest_framework.test import APIClient

    assert APIClient().get(cw.url(world.a.env, "messages")).status_code in (401, 403)


@pytest.mark.parametrize("path", ["accounts.grant/1", "nothing.here/1", "tenancy.environment/x"])
def test_a_model_without_a_chatter_or_a_bad_id_is_not_found(world, path):
    answer = api_as(world.admin).get(f"/api/v1/mail/threads/{path}/messages/")
    assert answer.status_code == 404


# 2. the mention list, and mentions sent by hand
def test_the_mention_list_holds_only_people_who_can_read_the_record(world):
    make_user("nobody-here")
    gone = cw.staff("gone", world.b.client)
    gone.is_active = False
    gone.save()
    track(gone, world.admin)
    names = {p["username"] for p in api_as(world.bob).get(cw.url(world.b.env, "mentions")).json()}
    assert {"bob", "chatter-boss"} <= names
    assert not names & {"ann", "amy", "nobody-here", "gone", system_actor().username}


def test_a_mention_of_someone_outside_the_list_notifies_nobody(world):
    ids = [world.bob.pk, world.amy.pk, system_actor().pk, 999999]
    sent = cw.post(world.ann, world.a.env, body="@bob @amy", kind="note", mentions=ids)
    assert sent.status_code == 201
    assert cw.notified(sent.json()["id"]) == {"amy"}


# 3. followers
def test_a_follower_must_be_able_to_read_the_record(world):
    boss = api_as(world.admin)
    bad = boss.post(cw.url(world.a.env, "followers"), {"person": world.bob.pk}, format="json")
    assert bad.status_code == 400
    good = boss.post(cw.url(world.a.env, "followers"), {"person": world.amy.pk}, format="json")
    assert good.status_code == 201


def test_managing_other_followers_needs_write_access(world):
    ann, followers = api_as(world.ann), cw.url(world.a.env, "followers")
    other = ann.post(followers, {"person": world.amy.pk}, format="json")
    assert other.status_code == 403
    assert ann.post(followers, {}, format="json").status_code == 201
    api_as(world.amy).post(followers, {}, format="json")
    assert ann.delete(f"{followers}{world.amy.pk}/").status_code == 403
    assert (
        ann.patch(f"{followers}{world.amy.pk}/", {"subtypes": []}, format="json").status_code == 403
    )
    assert ann.delete(f"{followers}{world.ann.pk}/").status_code == 204


def test_write_access_for_one_client_manages_no_follower_at_another(world):
    person = make_user("two-clients")
    for role, client in (
        (cw.role("onlooker", "view_inventory"), world.a.client),
        (cw.role("receiver", "view_inventory", "take_over_incidents"), world.b.client),
    ):
        Grant.objects.create(user=person, role=role, client=client)
    api, body = api_as(person), {"person": world.admin.pk}
    for env, status in ((world.a.env, 403), (world.b.env, 201)):
        followers = cw.url(cw.incident(env, None), "followers")
        assert api.get(followers).json()["can_manage"] is (status == 201)
        assert api.post(followers, body, format="json").status_code == status


def test_a_follower_who_lost_access_is_not_notified(world):
    for person in (world.ann, world.amy):
        api_as(person).post(cw.url(world.a.env, "followers"), {}, format="json")
    Grant.objects.filter(user=world.amy).delete()
    sent = cw.post(world.admin, world.a.env)
    assert cw.notified(sent.json()["id"]) == {"ann"}


# 4. editing and deleting
def test_only_the_author_edits_and_only_an_administrator_deletes_for_others(world):
    message = cw.post(world.ann, world.a.env, body="first words").json()["id"]
    amy, boss = api_as(world.amy), api_as(world.admin)
    where = cw.message_url(message)
    assert amy.patch(where, {"body": "x"}, format="json").status_code == 403
    assert amy.delete(where).status_code == 403
    edited = api_as(world.ann).patch(where, {"body": "second words"}, format="json")
    assert edited.status_code == 200 and edited.json()["edited_at"]
    assert boss.delete(where).status_code == 204
    for action in ("mail.message_edited", "mail.message_deleted"):
        event = AuditEvent.objects.get(action=action, outcome="success")
        assert (event.target_type, event.target_id) == (
            "tenancy.environment", str(world.a.env.pk),
        )  # fmt: skip
        whose = {"author": world.ann.pk, "attachments": 0} if "deleted" in action else {}
        assert event.detail == {"message": message, **whose}
    assert "words" not in str(list(AuditEvent.objects.values()))


def test_the_audit_log_says_whose_message_was_deleted_and_how_many_files_went(world):
    two = [SimpleUploadedFile(f"secret-{n}.txt", bytes([n])) for n in range(2)]
    sent = cw.post(world.ann, world.a.env, body="secret words", files=two).json()["id"]
    assert api_as(world.admin).delete(cw.message_url(sent)).status_code == 204
    event = AuditEvent.objects.get(action="mail.message_deleted")
    assert event.actor == world.admin
    assert event.detail == {"message": sent, "author": world.ann.pk, "attachments": 2}
    assert "secret" not in str(list(AuditEvent.objects.values()))


def test_a_tracking_message_cannot_be_changed(world):
    message = cw.entries(world.a.env).get(kind="tracking")
    boss = api_as(world.admin)
    assert boss.patch(cw.message_url(message.pk), {"body": "x"}, format="json").status_code == 409
    assert boss.delete(cw.message_url(message.pk)).status_code == 409


# 5. Clear history
def test_clear_history_needs_its_permission(world):
    env = world.a.env
    answer = api_as(world.ann).post(cw.action_url(env), {"count": 1}, format="json")
    assert answer.status_code == 403
    assert AuditEvent.objects.filter(actor=world.ann, outcome="denied").exists()
    assert cw.entries(env).count() == 1
    seen = api_as(world.ann).get(f"/api/v1/models/tenancy.environment/{env.pk}").json()
    assert "clear_history" not in seen["actions"]
    seen = api_as(world.admin).get(f"/api/v1/models/tenancy.environment/{env.pk}").json()
    assert seen["actions"]["clear_history"] == {"allowed": True}


def test_clear_history_permission_counts_only_where_it_is_held(world):
    """Cleared through client A's role, read through client B's: B stays closed."""
    role = cw.role("historian", "view_inventory", CLEAR)
    Grant.objects.create(user=world.ann, role=role, client=world.b.client)
    ann = api_as(world.ann)
    held = ann.post(cw.action_url(world.b.env), {"count": 1}, format="json")
    assert held.status_code == 200, held.content
    assert ann.post(cw.action_url(world.a.env), {"count": 1}, format="json").status_code == 403


def test_clear_history_does_not_reach_the_parents_of_an_assigned_environment(world):
    """The client and the project are shown as the way to the environment, nothing more."""
    env = world.a.env
    api = api_as(one_environment(world, cw.role("historian", "view_inventory", CLEAR)))
    for record in (world.a.client, world.a.project):
        assert api.post(cw.action_url(record), {"count": 1}, format="json").status_code == 403
        assert cw.entries(record).count() == 1
    assert api.post(cw.action_url(env), {"count": 1}, format="json").status_code == 200


def test_clear_history_of_a_server_takes_the_level_all(world):
    """A server belongs to no client, so a level for assigned clients never reaches it."""
    from fleet.agents.models import Host

    host = Host.objects.create(name="h1", created_by=world.admin)
    track(host, world.admin)
    PersonCapability.objects.create(user=world.ann, capability="discover_hosts", level="all")
    held = PersonCapability.objects.create(user=world.ann, capability=CLEAR, level="assigned")
    ann = api_as(world.ann)
    assert ann.get(cw.url(host, "messages")).status_code == 200
    assert ann.post(cw.action_url(host), {"count": 1}, format="json").status_code == 403
    held.level = "all"
    held.save()
    assert ann.post(cw.action_url(host), {"count": 1}, format="json").status_code == 200


def test_clear_history_removes_everything_but_the_followers(
    world, filestore, django_capture_on_commit_callbacks
):
    from mail.models import Attachment, Follower, Notification, TrackingValue

    env = world.a.env
    PersonCapability.objects.create(user=world.ann, capability=CLEAR, level="assigned")
    upload(world.amy, env, "secret-name.txt", b"secret file", body="secret words")
    cw.post(world.ann, env, kind="note", mentions=[world.amy.pk])
    renamed = api_as(world.admin).patch(
        f"/api/v1/models/tenancy.environment/{env.pk}", {"name": "New name"}, format="json"
    )
    assert renamed.status_code == 200
    assert len(stored(filestore)) == 1
    followers = set(Follower.objects.values_list("person_id", flat=True))
    ann = api_as(world.ann)

    stale = ann.post(cw.action_url(env), {"count": 3}, format="json")
    assert (stale.status_code, stale.json()["count"]) == (409, 4)
    assert ann.post(cw.action_url(env), {}, format="json").status_code == 400
    assert cw.entries(env).count() == 4

    with django_capture_on_commit_callbacks(execute=True):
        assert ann.post(cw.action_url(env), {"count": 4}, format="json").status_code == 200
    assert not cw.entries(env).exists()
    assert not Attachment.objects.exists() and not Notification.objects.exists()
    assert not TrackingValue.objects.filter(message__record_id=str(env.pk)).exists()
    assert stored(filestore) == []
    assert set(Follower.objects.values_list("person_id", flat=True)) == followers
    event = AuditEvent.objects.get(action="mail.history_cleared")
    assert (event.actor, event.target_type, event.target_id) == (
        world.ann, "tenancy.environment", str(env.pk),
    )  # fmt: skip
    assert event.detail == {"messages": 1, "notes": 1, "changes": 2, "attachments": 1}
    assert cw.entries(world.b.env).exists()


# 6. attachments
def test_a_file_over_the_limit_is_refused_before_it_is_stored(world, filestore):
    one_mb()
    big = upload(world.ann, world.a.env, "big.bin", b"x" * (1024 * 1024 + 1))
    assert big.status_code == 413
    assert "1 MB" in big.json()["detail"]
    assert stored(filestore) == [] and not cw.entries(world.a.env).filter(kind="message").exists()
    assert upload(world.ann, world.a.env, "ok.bin", b"x" * 1024 * 1024).status_code == 201


@pytest.mark.parametrize("name, content", [("a.svg", cw.SVG), ("a.html", b"<script>1</script>")])
def test_active_content_is_only_ever_downloaded(world, name, content):
    found = upload(world.ann, world.a.env, name, content).json()["attachments"][0]
    assert found["previewable"] is False
    ann = api_as(world.ann)
    answer = ann.get(f"/api/v1/mail/attachments/{found['id']}/download")
    assert answer["Content-Disposition"].startswith("attachment")
    assert answer["X-Content-Type-Options"] == "nosniff"
    assert answer["Content-Type"] == "application/octet-stream"
    assert answer.getvalue() == content
    assert ann.get(f"/api/v1/mail/attachments/{found['id']}/preview").status_code == 404


def test_a_preview_goes_by_the_bytes_not_the_name(world):
    ann = api_as(world.ann)
    real = upload(world.ann, world.a.env, "x.svg", cw.PNG).json()["attachments"][0]
    answer = ann.get(f"/api/v1/mail/attachments/{real['id']}/preview")
    assert (answer.status_code, answer["Content-Type"]) == (200, "image/png")
    assert answer["X-Content-Type-Options"] == "nosniff"
    fake = upload(world.ann, world.a.env, "x.png", cw.SVG).json()["attachments"][0]
    assert ann.get(f"/api/v1/mail/attachments/{fake['id']}/preview").status_code == 404


def test_the_stored_path_is_the_checksum_not_the_name(world, filestore):
    import hashlib

    upload(world.ann, world.a.env, "../../x", b"payload")
    [path] = stored(filestore)
    assert path.name == hashlib.sha256(b"payload").hexdigest()


def test_a_failed_post_leaves_no_file_and_no_message(world, filestore, monkeypatch):
    from mail import routing

    def fail(*args):
        raise RuntimeError("no")

    upload(world.ann, world.a.env, "kept.txt", b"kept")
    monkeypatch.setattr(routing, "notify", fail)
    for content in (b"new", b"kept"):  # the second is also the file of an earlier message
        with pytest.raises(RuntimeError):
            upload(world.ann, world.a.env, "a.txt", content)
    assert len(stored(filestore)) == 1
    assert cw.entries(world.a.env).filter(kind="message").count() == 1


def test_one_key_for_two_different_posts_is_refused(world):
    def send(content, mentions):
        files = [SimpleUploadedFile("a.txt", b"first"), SimpleUploadedFile("a.txt", content)]
        return api_as(world.ann).post(
            cw.url(world.a.env, "messages"),
            {"kind": "note", "body": "x", "files": files, "mentions": mentions},
            format="multipart",
            headers={"Idempotency-Key": "one"},
        )

    amy, boss = world.amy.pk, world.admin.pk
    first = send(b"same", [amy, boss])
    assert first.status_code == 201 and len(first.json()["attachments"]) == 2
    assert cw.notified(first.json()["id"]) == {"amy", "chatter-boss"}
    assert send(b"same", [amy, boss]).json()["id"] == first.json()["id"]
    assert send(b"else", [amy, boss]).status_code == 409
    assert send(b"same", [world.ann.pk, boss]).status_code == 409
    assert cw.entries(world.a.env).filter(kind="note").count() == 1


def test_a_file_shared_by_two_messages_goes_with_the_last(
    world, filestore, django_capture_on_commit_callbacks
):
    first = upload(world.ann, world.a.env, "one.txt", b"same").json()["id"]
    second = upload(world.bob, world.b.env, "two.txt", b"same").json()["id"]
    assert len(stored(filestore)) == 1
    boss = api_as(world.admin)
    with django_capture_on_commit_callbacks(execute=True):
        boss.delete(cw.message_url(first))
    assert len(stored(filestore)) == 1
    with django_capture_on_commit_callbacks(execute=True):
        boss.delete(cw.message_url(second))
    assert stored(filestore) == []


def test_the_limit_counts_all_files_of_one_message_together(world, filestore):
    one_mb()
    half = [SimpleUploadedFile(f"{n}.bin", bytes([n]) * (MB // 2)) for n in range(3)]
    assert cw.post(world.ann, world.a.env, files=half[:2]).status_code == 201
    for file in half:
        file.seek(0)
    refused = cw.post(world.ann, world.a.env, files=half)
    assert refused.status_code == 413
    assert refused.json()["detail"] == "The files of one message may be at most 1 MB together."
    assert len(stored(filestore)) == 2


EDGE = "XX"
PARTS = [
    'name="kind"\r\n\r\nnote',
    'name="body"\r\n\r\nhello there',
    f'name="files"; filename="a.bin"\r\n\r\n{"a" * 5000}',
    f'name="files"; filename="b.bin"\r\n\r\n{"b" * 5000}',
]
FORM = "".join(f"--{EDGE}\r\nContent-Disposition: form-data; {p}\r\n" for p in PARTS)
WHOLE = f"{FORM}--{EDGE}--\r\n".encode()
CUTS = {
    "in the text": b"hello",
    "before the files": b"hello there\r\n",
    "in the first file": b"a" * 4000,
    "in the second file's name": b"a\r\n--XX\r\nContent-Dis",
    "in the second file": b"b" * 4000,
    "nowhere": WHOLE,
}


@pytest.mark.parametrize("who", ["session", "token"])
@pytest.mark.parametrize("where", CUTS)
def test_an_upload_that_breaks_off_is_not_posted(world, filestore, where, who):
    """The connection ends early: the server gets fewer bytes than announced, and no error."""
    api = session(world.ann) if who == "session" else robot(world)
    arrived = WHOLE[: WHOLE.index(CUTS[where]) + len(CUTS[where])]

    def send(content):
        return api.post(
            cw.url(world.a.env, "messages"),
            b"",
            content_type=f"multipart/form-data; boundary={EDGE}",
            headers={"Idempotency-Key": "broken"},
            **{"wsgi.input": io.BytesIO(content), "CONTENT_LENGTH": str(len(WHOLE))},
        )

    if arrived != WHOLE:
        broken = send(arrived)
        assert broken.status_code == 400, broken.content
        assert broken.json() == {"files": ["The upload broke off. Send it again."]}
        assert stored(filestore) == []
        assert not cw.entries(world.a.env).filter(kind="note").exists()
    sent = send(WHOLE)  # the second try, with the same key
    assert sent.status_code == 201, sent.content
    assert [a["size"] for a in sent.json()["attachments"]] == [5000, 5000]


def test_a_form_without_its_end_is_not_posted(world, filestore):
    """As above, by a sender that announces only what it sent."""
    answer = api_as(world.ann).generic(
        "POST",
        cw.url(world.a.env, "messages"),
        WHOLE[: WHOLE.index(b"b" * 4000) + 4000].decode(),
        content_type=f"multipart/form-data; boundary={EDGE}",
    )
    assert answer.status_code == 400
    assert stored(filestore) == [] and not cw.entries(world.a.env).filter(kind="note").exists()


def test_a_used_key_does_not_hide_a_file_over_the_limit(world):
    one_mb()

    def send(*contents):
        files = [SimpleUploadedFile("a", content) for content in contents]
        return api_as(world.ann).post(
            cw.url(world.a.env, "messages"),
            {"kind": "note", "body": "x", "files": files},
            format="multipart",
            headers={"Idempotency-Key": "used"},
        )

    first = send(b"one")
    assert first.status_code == 201
    assert send(b"one", b"x" * (MB + 1)).status_code == 413
    assert send(b"one", b"two").status_code == 409
    assert send(b"one").json() == first.json()


# 7. text
@pytest.mark.parametrize("verb", ["post", "patch"])
def test_a_text_has_a_limit_and_the_answer_names_it(world, verb):
    first = cw.message_url(cw.post(world.ann, world.a.env).json()["id"])

    def send(body):
        if verb == "post":
            return cw.post(world.ann, world.a.env, body=body)
        return api_as(world.ann).patch(first, {"body": body}, format="json")

    assert send("é" * 65_536).status_code in (200, 201)
    # a browser sends a line break in a form as two characters; it counts as the one it is
    assert send("a\r\n" * 32_767 + "aa").status_code in (200, 201)
    refused = send("x" * 65_537)
    assert refused.status_code == 400
    assert refused.json() == {"body": ["A text may be at most 65,536 characters long."]}


# 8. what an answer tells
@pytest.mark.parametrize("what", ["patch", "delete", "download", "preview"])
def test_a_missing_id_and_another_clients_id_get_the_same_answer(world, what):
    sent = upload(world.bob, world.b.env, "a.png", cw.PNG).json()
    ann = api_as(world.ann)

    def ask(message, file):
        if what in ("download", "preview"):
            return ann.get(f"/api/v1/mail/attachments/{file}/{what}")
        return getattr(ann, what)(cw.message_url(message), {"body": "x"}, format="json")

    foreign, missing = ask(sent["id"], sent["attachments"][0]["id"]), ask(987654, 987654)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.content == missing.content


@pytest.mark.parametrize("key", [False, True])
@pytest.mark.parametrize("who", ["session", "token"])
def test_files_are_read_only_for_a_record_the_person_can_open(world, monkeypatch, who, key):
    from mail import attachments

    read = []
    real = attachments.LimitHandler.receive_data_chunk

    def count(self, raw, start):
        read.append(len(raw))
        return real(self, raw, start)

    monkeypatch.setattr(attachments.LimitHandler, "receive_data_chunk", count)
    api = session(world.ann) if who == "session" else robot(world)

    def send(record):
        body = {"kind": "note", "body": "x", "files": [SimpleUploadedFile("a", b"x" * MB)]}
        extra = {"headers": {"Idempotency-Key": f"k{record.pk}"}} if key else {}
        return api.post(cw.url(record, "messages"), body, format="multipart", **extra)

    assert send(world.b.env).status_code == 404
    assert read == []
    assert send(world.a.env).status_code == 201
    assert sum(read) == MB


def test_a_post_without_a_session_or_a_csrf_token_is_refused_as_before(world):
    body = {"kind": "note", "body": "x"}
    for record in (world.a.env, world.b.env):
        nobody, where = APIClient(), cw.url(record, "messages")
        asked, sent = nobody.get(where), nobody.post(where, body, format="json")
        assert asked.status_code in (401, 403)
        assert (sent.status_code, sent.content) == (asked.status_code, asked.content)
    api = session(world.ann)
    api.credentials()
    answer = api.post(cw.url(world.a.env, "messages"), body, format="json")
    assert answer.status_code == 403


def test_a_repeated_post_is_not_answered_after_the_rights_are_gone(world):
    def send():
        return api_as(world.ann).post(
            cw.url(world.a.env, "messages"),
            {"kind": "note", "body": "words"},
            format="json",
            headers={"Idempotency-Key": "again"},
        )

    assert send().status_code == 201
    Grant.objects.filter(user=world.ann).delete()
    assert send().status_code == 404


def keyed(world):
    return api_as(world.ann).post(
        cw.url(world.a.env, "messages"),
        {"kind": "note", "body": "secret words", "files": [SimpleUploadedFile("secret.txt", b"x")]},
        format="multipart",
        headers={"Idempotency-Key": "kept"},
    )


def test_the_answer_kept_for_a_repeated_post_holds_no_text(world):
    from base.accounts.models import IdempotencyRecord
    from base.vault.crypto import cipher

    sent = keyed(world).json()
    kept = IdempotencyRecord.objects.get(key="kept")
    saved = json.loads(cipher("idempotency").decrypt(kept.payload.encode()))
    assert "secret" not in json.dumps(saved)
    assert saved["body"] == sent["id"]
    again = keyed(world)
    assert (again.status_code, again.json()) == (201, sent)
    assert again["Idempotent-Replayed"] == "true"


@pytest.mark.parametrize("way", ["cleared", "deleted"])
def test_a_repeated_post_brings_nothing_back(world, way):
    message = keyed(world).json()["id"]
    boss = api_as(world.admin)
    if way == "cleared":
        gone = boss.post(cw.action_url(world.a.env), {"count": 2}, format="json")
    else:
        gone = boss.delete(cw.message_url(message))
    assert gone.status_code in (200, 204)
    again = keyed(world)
    assert again.status_code == 404 and b"secret" not in again.content
    assert not cw.entries(world.a.env).filter(kind="note").exists()


def test_a_repeated_post_shows_the_text_as_it_is_now(world):
    message = keyed(world).json()["id"]
    ann = api_as(world.ann)
    assert ann.patch(cw.message_url(message), {"body": "new"}, format="json").status_code == 200
    again = keyed(world).json()
    assert (again["id"], again["body"]) == (message, "new")


# 9. a client or project seen only as the way to an environment
def test_one_environment_does_not_open_the_chatter_of_its_client_and_project(world):
    person = one_environment(world)
    api = api_as(person)
    for record in (world.a.client, world.a.project):
        label = record._meta.label_lower
        note = upload(world.admin, record, "a.png", cw.PNG, kind="note").json()
        assert api.get(f"/api/v1/models/{label}/{record.pk}").status_code == 200  # still shown
        for part in ("messages", "followers", "mentions", "attachments"):
            assert api.get(cw.url(record, part)).status_code == 404, part
        assert cw.post(person, record).status_code == 404
        assert api.post(cw.url(record, "followers"), {}, format="json").status_code == 404
        file = note["attachments"][0]["id"]
        for way in ("download", "preview"):
            assert api.get(f"/api/v1/mail/attachments/{file}/{way}").status_code == 404
        offered = api_as(world.admin).get(cw.url(record, "mentions")).json()
        assert "one-environment" not in {p["username"] for p in offered}
        added = api_as(world.admin).post(
            cw.url(record, "followers"), {"person": person.pk}, format="json"
        )
        assert added.status_code == 400
        sent = cw.post(world.admin, record, kind="note", mentions=[person.pk, world.ann.pk])
        assert cw.notified(sent.json()["id"]) == {"ann"}
    assert api.get(cw.url(world.a.env, "messages")).status_code == 200
    assert cw.post(person, world.a.env).status_code == 201


def test_one_project_opens_its_own_chatter_and_not_its_clients(world):
    person = make_user("one-project")
    role = Role.objects.get(key="developer")
    Grant.objects.create(user=person, role=role, project=world.a.project)
    api = api_as(person)
    assert api.get(cw.url(world.a.project, "messages")).status_code == 200
    assert api.get(cw.url(world.a.client, "messages")).status_code == 404


def test_the_record_says_whether_its_chatter_is_there(world):
    """The form leaves the chatter out by this field, so nobody meets an empty box."""

    def shown(person, record):
        where = f"/api/v1/models/{record._meta.label_lower}/{record.pk}"
        return api_as(person).get(where).json()["has_chatter"]

    person = one_environment(world)
    for record in (world.a.client, world.a.project):
        assert shown(person, record) is False
        assert shown(world.ann, record) is True
        assert shown(world.admin, record) is True


# 10. who may silence or clear
def test_a_reader_of_an_operation_manages_no_other_follower(world):
    op = rules_world.operation(
        "followed", world.admin, {"target_client": world.a.client, "client": world.a.client}
    )
    ann, boss, where = api_as(world.ann), api_as(world.admin), cw.url(op, "followers")
    assert [p["username"] for p in ann.get(where).json()["results"]] == ["chatter-boss"]
    assert ann.get(where).json()["can_manage"] is False
    assert ann.delete(f"{where}{world.admin.pk}/").status_code == 403
    silenced = ann.patch(f"{where}{world.admin.pk}/", {"subtypes": []}, format="json")
    assert silenced.status_code == 403
    assert ann.post(where, {}, format="json").status_code == 201
    assert boss.delete(f"{where}{world.ann.pk}/").status_code == 204


def test_managing_another_persons_following_is_in_the_audit_log(world):
    where = cw.url(world.a.env, "followers")
    ann, boss = api_as(world.ann), api_as(world.admin)
    events = AuditEvent.objects.filter(action__startswith="mail.follower")
    ann.post(where, {}, format="json")
    ann.patch(f"{where}{world.ann.pk}/", {"subtypes": []}, format="json")
    ann.delete(f"{where}{world.ann.pk}/")
    assert not events.exists()  # a person's own choice
    ann.post(where, {}, format="json")
    assert boss.patch(f"{where}{world.ann.pk}/", {"subtypes": []}, format="json").status_code == 200
    assert boss.delete(f"{where}{world.ann.pk}/").status_code == 204
    found = events.order_by("pk")
    assert [e.action for e in found] == ["mail.follower_changed", "mail.follower_removed"]
    for event in found:
        assert (event.actor, event.target_type, event.target_id, event.detail) == (
            world.admin, "tenancy.environment", str(world.a.env.pk), {"person": world.ann.pk},
        )  # fmt: skip


def test_a_right_to_see_servers_widens_no_right_to_clear(world):
    from fleet.agents.models import Host

    host = Host.objects.create(name="h1", created_by=world.admin)
    track(host, world.admin)
    op = rules_world.operation("on-a-server", world.admin, {"target_host": host})
    cw.post(world.admin, op)
    PersonCapability.objects.create(user=world.ann, capability="discover_hosts", level="all")
    held = PersonCapability.objects.create(user=world.ann, capability=CLEAR, level="assigned")
    ann = api_as(world.ann)
    assert ann.get(cw.url(op, "messages")).status_code == 200
    assert ann.post(cw.action_url(op), {"count": 1}, format="json").status_code == 403
    held.level = "all"
    held.save()
    assert ann.post(cw.action_url(op), {"count": 1}, format="json").status_code == 200


def test_clearing_at_assigned_stays_with_the_client_it_is_held_for(world):
    """Asked on every model whose records belong to a client."""
    role = cw.role("historian", "view_inventory", CLEAR)
    Grant.objects.create(user=world.ann, role=role, client=world.b.client)
    ann = api_as(world.ann)
    for made, status in ((world.a, 403), (world.b, 200)):
        op = rules_world.operation(
            f"of-{made.client.name}", world.admin,
            {"target_client": made.client, "client": made.client},
        )  # fmt: skip
        for record in (op, cw.incident(made.env, world.admin), made.client, made.project, made.env):
            count = cw.entries(record).count()
            answer = ann.post(cw.action_url(record), {"count": count}, format="json")
            assert answer.status_code == status, record


def test_a_service_account_does_not_clear_a_history(world):
    api = robot(world, CLEAR)
    assert api.get(cw.url(world.a.env, "messages")).status_code == 200
    assert api.post(cw.action_url(world.a.env), {"count": 1}, format="json").status_code == 403
    assert cw.entries(world.a.env).count() == 1
