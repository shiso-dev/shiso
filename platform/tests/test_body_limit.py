"""SHISO refuses what is too large before it reads it (inet2)."""

import asyncio
import json
from typing import Any

import pytest
from django.conf import settings
from django.core.asgi import get_asgi_application
from django.core.files.uploadedfile import SimpleUploadedFile, TemporaryUploadedFile
from django.test import override_settings

from base.tests.agents_helpers import signed_headers
from base.tests.invitations_grants_helpers import api_as
from fleet.tests.agents_helpers import make_agent
from tests import chatter_world as cw

MB = 1024 * 1024
LIMIT = 2621440  # Django's own default, DATA_UPLOAD_MAX_MEMORY_SIZE
AGENT_LIMIT = 256 * 1024
LOGIN = "/accounts/login/"


@pytest.fixture
def temporary(settings, tmp_path, monkeypatch):
    """The temporary files Django makes for uploads, in a folder of this test."""
    settings.FILE_UPLOAD_TEMP_DIR = str(tmp_path)
    settings.MEDIA_ROOT = str(tmp_path / "filestore")
    made: list[str] = []
    original = TemporaryUploadedFile.__init__

    def spy(self: Any, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        made.append(self.temporary_file_path())

    monkeypatch.setattr(TemporaryUploadedFile, "__init__", spy)
    return made


def big(size: int) -> SimpleUploadedFile:
    return SimpleUploadedFile("big.bin", b"x" * size)


def post_bytes(client: Any, path: str, size: int, kind: str = "application/json", **extra: Any):
    return client.generic("POST", path, b" " * size, content_type=kind, **extra)


@pytest.mark.django_db
def test_a_large_file_to_the_sign_in_is_refused_and_never_stored(client, temporary):
    answer = client.post(LOGIN, {"file": big(11 * MB)})
    assert answer.status_code == 413
    assert answer["Content-Type"].startswith("text/plain") and answer.content
    assert temporary == []


@pytest.mark.django_db
@pytest.mark.parametrize("length", ["-1", "many"])
def test_a_wrong_content_length_reads_no_file(client, temporary, length):
    client.raise_request_exception = False
    client.post(LOGIN, {"file": big(3 * MB)}, CONTENT_LENGTH=length)
    assert temporary == []


@pytest.mark.django_db
def test_just_under_passes_and_just_over_does_not(client):
    assert settings.DATA_UPLOAD_MAX_MEMORY_SIZE == LIMIT
    path = "/api/v1/models/accounts.grant/"
    assert post_bytes(client, path, LIMIT).status_code != 413
    answer = post_bytes(client, path, LIMIT + 1)
    assert answer.status_code == 413
    assert set(answer.json()) == {"detail"}


@pytest.mark.django_db
def test_an_agent_path_keeps_the_contracts_shape(client):
    answer = post_bytes(client, "/agent/v1/heartbeat", 3 * MB)
    assert answer.status_code == 413
    assert answer.json()["error"]["code"] == "payload_too_large"
    assert answer["Shiso-Agent-Protocol"] == "1"  # as every answer to an agent
    sent = talk(live(), "/agent/v1/logs/next", [b"x" * MB])
    assert dict(sent[0]["headers"])[b"shiso-agent-protocol"] == b"1"
    assert json.loads(sent[1]["body"])["error"]["code"] == "payload_too_large"


@pytest.mark.django_db
def test_a_message_takes_a_file_but_no_large_json(temporary):
    world = cw.build()
    url = cw.url(world.a.env, "messages")
    sent = cw.post(world.ann, world.a.env, files=[big(5 * MB)])
    assert sent.status_code == 201, sent.content
    posted = cw.entries(world.a.env).count()
    text = json.dumps({"kind": "message", "body": "x" * (3 * MB)})
    answer = api_as(world.ann).generic("POST", url, text, content_type="application/json")
    assert answer.status_code == 413
    assert cw.entries(world.a.env).count() == posted


@pytest.mark.django_db
def test_a_multipart_form_elsewhere_is_refused(client):
    for method, path in (("PATCH", "/api/v1/mail/messages/1/"), ("POST", "/api/v1/nothing")):
        answer = client.generic(
            method, path, b"x" * (3 * MB), content_type="multipart/form-data; boundary=b"
        )
        assert answer.status_code == 413, path


# The live process ------------------------------------------------------------------------------


def talk(
    app: Any,
    path: str,
    chunks: list[bytes],
    headers: list[tuple[bytes, bytes]] | None = None,
    method: str = "POST",
    hang_up: bool = False,
) -> list[dict[str, Any]]:
    """One request through an ASGI application; the messages it sent."""
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "headers": [(b"host", b"testserver"), *(headers or [])],
        "server": ("testserver", 80), "client": ("127.0.0.1", 5000), "scheme": "http",
    }  # fmt: skip
    coming: list[dict[str, Any]] = [
        {"type": "http.request", "body": c, "more_body": hang_up or i < len(chunks) - 1}
        for i, c in enumerate(chunks)
    ]
    if hang_up:
        coming.append({"type": "http.disconnect"})
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        if coming:
            return coming.pop(0)
        await asyncio.sleep(3600)  # the visitor stays connected
        raise AssertionError

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    async def main() -> None:
        await asyncio.wait_for(app(scope, receive, send), 30)

    asyncio.run(main())
    return sent


def live() -> Any:
    from shiso.asgi import application

    return application


@pytest.mark.parametrize("path", ["/api/v1/bus", "/nothing/here"])
@pytest.mark.parametrize("declared", [True, False])
def test_the_live_process_refuses_a_large_body(path, declared):
    body = [b"x" * 100_000] * 3
    headers = [(b"content-length", b"300000")] if declared else []
    sent = talk(live(), path, body, headers)
    assert sent[0]["status"] == 413
    if path.startswith("/api/"):
        assert "detail" in json.loads(sent[1]["body"])
    else:  # a page gets the words alone
        assert sent[1]["body"] == b"The request is too large."


@pytest.mark.parametrize("length", [b"-1", b"many", b"10"])
def test_the_live_process_counts_whatever_the_header_says(length):
    sent = talk(live(), "/nothing", [b"x" * 100_000] * 3, [(b"content-length", length)])
    assert sent[0]["status"] == 413


def test_a_visitor_who_hangs_up_is_not_an_error():
    assert talk(live(), "/api/v1/bus", [b"x"], hang_up=True) == []


def test_a_held_request_still_hears_from_the_visitor_after_its_body():
    from shiso.asgi import limit_body

    heard: list[dict[str, Any]] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        heard.extend([await receive(), await receive()])

    talk(limit_body(inner, 10), "/x", [b"ab", b"cd"], hang_up=True)
    assert heard == []  # it left before its body was whole
    coming: list[dict[str, Any]] = [
        {"type": "http.request", "body": b"ab", "more_body": True},
        {"type": "http.request", "body": b"cd", "more_body": False},
        {"type": "http.disconnect"},
    ]

    async def receive() -> dict[str, Any]:
        return coming.pop(0)

    scope = {"type": "http", "path": "/x", "headers": []}
    asyncio.run(limit_body(inner, 10)(scope, receive, None))
    assert heard[0] == {"type": "http.request", "body": b"abcd", "more_body": False}
    assert heard[1] == {"type": "http.disconnect"}


def test_lifespan_goes_to_the_application_untouched():
    from shiso.asgi import limit_body

    seen: list[Any] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        seen.append((scope["type"], receive, send))

    async def receive() -> dict[str, Any]:
        return {}

    async def send(message: Any) -> None:
        pass

    asyncio.run(limit_body(inner, 10)({"type": "lifespan"}, receive, send))
    assert seen == [("lifespan", receive, send)]


@pytest.mark.django_db(transaction=True)
def test_a_body_just_under_the_limit_arrives_whole_at_the_agents_log_route():
    agent, client = make_agent()
    path = "/agent/v1/logs/" + "a" * 32 + "/reply"
    body = json.dumps({"pad": "x" * (AGENT_LIMIT - 20)}).encode()
    meta = signed_headers(client.key, str(agent.pk), "POST", path, body)
    headers = [
        (k.removeprefix("HTTP_").replace("_", "-").lower().encode(), v.encode())
        for k, v in meta.items()
    ]
    headers += [(b"content-type", b"application/json"), (b"content-length", b"%d" % len(body))]
    with override_settings(ROOT_URLCONF="shiso.live_urls", MIDDLEWARE=settings.LIVE_MIDDLEWARE):
        from shiso.asgi import limit_body

        app = limit_body(get_asgi_application(), AGENT_LIMIT)
        chunks = [body[i : i + 65536] for i in range(0, len(body), 65536)]
        sent = talk(app, path, chunks, headers)
    # the signature covers the whole body: 401 had any of it been lost
    assert sent[0]["status"] == 400, sent
    assert json.loads(sent[1]["body"])["error"]["code"] == "bad_request"
