"""Decision 0132: every unhandled 500 gets an ID, a scrubbed row and (for a signed-in person) a
scrubbed traceback in the response. Failures are forced in-process with monkeypatch. The recorder
writes on its own connection, so these tests commit (transaction=True)."""

import logging
import os
import uuid
from datetime import timedelta
from io import StringIO

import psycopg
import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection, transaction
from django.db.utils import ConnectionHandler
from django.test import Client
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts import services as account_services
from base.accounts.middleware import RequireMfaEnrolmentMiddleware
from base.audit.models import AuditEvent, ServerError
from base.audit.redaction import ScrubFilter, scrub_error_text
from base.audit.retention import prune_server_errors
from base.tests.db_roles_helpers import _manage
from base.tests.invitations_grants_helpers import make_admin, make_user
from fleet.agents import protocol, services
from fleet.tests.agents_helpers import make_agent
from shiso import search

pytestmark = pytest.mark.django_db(transaction=True)

API_TOKEN = "shiso_0a1b2c3d_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0U1v"
DSN = "postgresql://shiso_app:hunter2-planted@db.internal:5432/shiso"
SEARCH = "/api/v1/search?q=abc"


@pytest.fixture
def boom(monkeypatch):
    def raise_it(*args, **kwargs):
        raise RuntimeError(f"failed with {DSN} key {settings.SECRET_KEY} and {API_TOKEN}")

    monkeypatch.setattr(search.SearchView, "get", raise_it)


@pytest.fixture
def middleware_boom(monkeypatch):
    def fail(self, request):
        raise ValueError("middleware broke")

    monkeypatch.setattr(RequireMfaEnrolmentMiddleware, "__call__", fail)


def session_client(user) -> Client:
    client = Client(raise_request_exception=False)
    client.force_login(user)
    return client


def test_a_drf_view_500_gets_an_id_a_row_and_the_scrubbed_traceback_for_a_signed_in_person(boom):
    user = make_user("ann")
    response = session_client(user).get(SEARCH)
    body = response.json()
    assert response.status_code == 500 and response["Content-Type"] == "application/json"
    row = ServerError.objects.get(pk=body["error_id"])
    assert len(body["error_id"]) >= 20 and row.user_id == user.pk
    assert (row.method, row.path, row.status) == ("GET", SEARCH, 500)
    assert row.version == settings.SPECTACULAR_SETTINGS["VERSION"]
    assert row.exception_type == "builtins.RuntimeError"
    assert body["traceback"] == row.traceback and "RuntimeError" in row.traceback
    assert set(body) == {
        "error_id", "detail", "traceback", "occurred_at", "method", "path", "status", "version",
    }  # fmt: skip
    for secret in (DSN, "hunter2-planted", settings.SECRET_KEY, API_TOKEN):
        assert secret not in response.content.decode()
        assert secret not in row.message + row.traceback


def test_a_middleware_failure_is_recorded_too(middleware_boom):
    response = session_client(make_user("ann")).get("/api/v1/attention")
    assert response.status_code == 500
    assert ServerError.objects.get(pk=response.json()["error_id"]).message == "middleware broke"


def test_token_callers_get_the_id_and_detail_only(boom):
    admin = make_admin()
    sa = account_services.create_service_account(admin, admin, "svc")
    _, raw = account_services.issue_api_token(admin, sa)
    token = APIClient(raise_request_exception=False)
    token.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    response = token.get(SEARCH)
    assert response.status_code == 500 and set(response.json()) == {"error_id", "detail"}
    assert ServerError.objects.get(pk=response.json()["error_id"]).user_id == sa.pk
    # a session cookie does not turn a bearer request into a traceback
    mixed = session_client(make_user("bo")).get(SEARCH, HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert set(mixed.json()) == {"error_id", "detail"}


def test_anonymous_gets_the_id_only(middleware_boom):
    response = Client(raise_request_exception=False).get("/api/v1/attention")
    assert set(response.json()) == {"error_id", "detail"}
    assert ServerError.objects.get(pk=response.json()["error_id"]).user_id is None


def test_the_agent_500_is_unchanged_and_the_row_is_still_written(monkeypatch):
    _, agent = make_agent()

    def fail(*args, **kwargs):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(services, "record_heartbeat", fail)
    body = {
        "agent_version": "0.1.0", "machine_id": "0123456789abcdef0123456789abcdef",
        "protocol": {"min": 1, "max": 1}, "clock_skew_ms": 0, "unfinished": [],
    }  # fmt: skip
    response = agent.post("/agent/v1/heartbeat", body)
    assert response.status_code == 500 and response["Shiso-Agent-Protocol"] == "1"
    assert response.json() == protocol.internal_error_body()
    assert ServerError.objects.get().path == "/agent/v1/heartbeat"


def test_other_pages_keep_djangos_page_but_are_recorded(middleware_boom):
    response = Client(raise_request_exception=False).get("/accounts/login/")
    assert response.status_code == 500 and b"Server Error" in response.content
    assert not response["Content-Type"].startswith("application/json")
    assert ServerError.objects.get().message == "middleware broke"


def test_unauthenticated_lookup_is_a_401_or_403_and_never_the_payload():
    response = APIClient().get("/api/v1/errors/whatever/")
    assert response.status_code in (401, 403) and "error_id" not in response.json()


def test_a_database_failure_while_recording_still_returns_the_id(boom, monkeypatch, caplog):
    client = session_client(make_user("ann"))

    def down(self, alias):
        raise OperationalError("connection to server failed")

    with monkeypatch.context() as patch:
        patch.setattr(ConnectionHandler, "create_connection", down)
        with caplog.at_level(logging.ERROR):
            response = client.get(SEARCH)
    error_id = response.json()["error_id"]
    assert response.status_code == 500 and error_id
    assert any(error_id in r.getMessage() for r in caplog.records)  # the log still has it
    assert ServerError.objects.count() == 0


def test_the_stored_row_and_log_never_hold_frame_locals(monkeypatch, caplog):
    local_secret = "local-variable-canary-91"

    def fail(*args, **kwargs):
        canary = local_secret  # noqa: F841
        raise RuntimeError("short")

    monkeypatch.setattr(search.SearchView, "get", fail)
    with caplog.at_level(logging.ERROR):
        response = session_client(make_user("ann")).get(SEARCH)
    row = ServerError.objects.get(pk=response.json()["error_id"])
    assert local_secret not in row.traceback + row.message + caplog.text


def test_the_scrubber_removes_every_kind_of_secret():
    text = "\n".join(
        [
            f"key {settings.SECRET_KEY}", f"token {API_TOKEN}", DSN,
            "Authorization: Bearer abc.def-123", "headers={'Authorization': 'Bearer zzz999'}",
            "password=hunter2 pwd: 'p w' api_key=k1 ?token=t0k&x=1",
            "host=h password=pgpass dbname=d",
        ]
    )  # fmt: skip
    clean = scrub_error_text(text)
    for planted in (
        settings.SECRET_KEY, API_TOKEN, "hunter2", "abc.def-123", "zzz999", "pgpass", "k1",
        "t0k", "p w",
    ):  # fmt: skip
        assert planted not in clean, planted
    assert "db.internal:5432/shiso" in clean and "x=1" in clean  # only the secrets go
    assert "shiso_app:***@db.internal" in clean


# --- lookup --------------------------------------------------------------------------------------


def make_error(user=None) -> ServerError:
    return ServerError.objects.create(
        error_id=uuid.uuid4().hex, user=user, method="GET", path="/api/v1/x", version="1",
        exception_type="builtins.X", message="m", traceback="tb",
    )  # fmt: skip


def api_as(user) -> APIClient:
    client = APIClient()
    client.force_authenticate(user)
    return client


def test_lookup_admin_sees_any_owner_sees_own_others_and_unknown_get_the_same_404():
    ann, bo, admin = make_user("ann"), make_user("bo"), make_admin()
    mine = make_error(ann)
    audit_before = AuditEvent.objects.count()
    url = f"/api/v1/errors/{mine.error_id}/"
    for who in (ann, admin):
        body = api_as(who).get(url).json()
        assert body["error_id"] == mine.error_id and body["traceback"] == "tb"
    denied, unknown = api_as(bo).get(url), api_as(bo).get("/api/v1/errors/nope/")
    assert denied.status_code == unknown.status_code == 404
    assert denied.content == unknown.content
    assert AuditEvent.objects.count() == audit_before  # a lookup, denied or not, writes nothing


# --- retention -----------------------------------------------------------------------------------


def test_prune_dry_run_deletes_old_only_and_writes_one_audit_event():
    old, fresh = make_error(), make_error()
    ServerError.objects.filter(pk=old.pk).update(occurred_at=timezone.now() - timedelta(days=31))
    assert prune_server_errors(30, dry_run=True) == 1 and ServerError.objects.count() == 2
    assert not AuditEvent.objects.filter(action="retention.server_errors_pruned").exists()
    assert prune_server_errors(30) == 1
    assert list(ServerError.objects.values_list("pk", flat=True)) == [fresh.pk]
    event = AuditEvent.objects.get(action="retention.server_errors_pruned")
    assert event.detail["count"] == 1 and event.detail["days"] == 30 and event.detail["cutoff"]
    assert prune_server_errors(30) == 0
    assert AuditEvent.objects.filter(action="retention.server_errors_pruned").count() == 1


def test_the_command_defaults_to_thirty_days_and_reports():
    out = StringIO()
    call_command("prune", "prune_server_errors", "--dry-run", stdout=out)
    assert "older than 30 days" in out.getvalue()
    with pytest.raises(CommandError):
        call_command("prune", "prune_server_errors", "--days", "0")


def test_the_runtime_role_can_insert_and_select_errors_but_not_change_or_prune_them():
    proc = _manage(
        "migrate",
        SHISO_DB_USER="shiso_migrate",
        SHISO_DB_PASSWORD=os.environ["SHISO_MIGRATE_DB_PASSWORD"],
    )
    assert proc.returncode == 0, proc.stderr
    error_id = uuid.uuid4().hex
    with psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=os.environ["SHISO_DB_NAME"],
        user="shiso_app",
        password=os.environ["SHISO_DB_PASSWORD"],
        autocommit=True,
    ) as app:
        app.execute(
            "INSERT INTO audit_servererror (error_id, occurred_at, method, path, status, version,"
            " exception_type, message, traceback) VALUES (%s, now(), 'GET', '/', 500, '1', 'X',"
            " '', '')",
            [error_id],
        )
        assert app.execute(
            "SELECT 1 FROM audit_servererror WHERE error_id = %s", [error_id]
        ).fetchall() == [(1,)]
        for sql in (
            "UPDATE audit_servererror SET message = 'x'",
            "DELETE FROM audit_servererror",
            "TRUNCATE audit_servererror",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app.execute(sql)
    refused = _manage("prune", "prune_server_errors", SHISO_DB_USER="shiso_app")
    assert refused.returncode != 0 and "SHISO_PRUNE_DB_PASSWORD" in refused.stderr
    dry = _manage("prune", "prune_server_errors", "--dry-run", SHISO_DB_USER="shiso_app")
    assert dry.returncode == 0 and "older than" in dry.stdout  # a dry run only needs SELECT


def test_an_error_text_holds_the_password_of_no_database_role(monkeypatch):
    role = settings.DATABASES["default"] | {"PASSWORD": "prune-role-value"}
    monkeypatch.setitem(settings.DATABASES, "prune", role)
    assert "prune-role-value" not in scrub_error_text("could not sign in with prune-role-value")


# --- the values of a row in PostgreSQL's DETAIL ---------------------------------------------------

# Brackets, quotes, line breaks and the very words that end a detail; under PostgreSQL's 64 letters.
ROW_VALUE = "zq1 (a), 'b' \"c\").\nzq2) already exists.\nzq3"
CHAIN = "\n\nThe above exception was the direct cause of the following exception:\n\nIntegrityError"
ROW = "DETAIL:  Failing row contains "
TAKEN = "DETAIL:  Key (lower(name::text), size)="
EXCLUDED = "DETAIL:  Key (span)=({v}) conflicts with existing key (span)=({v})."


@pytest.mark.parametrize(
    "detail, expected",
    [
        (ROW + "(1, {v}, null).", ROW + "(***)."),
        (ROW + "(Authorization: {v}).", ROW + "(***)."),
        (TAKEN + "({v}, 2) already exists.", TAKEN + "(***) already exists."),
        (TAKEN + "({v}) is duplicated.", TAKEN + "(***) is duplicated."),
        (
            TAKEN + '({v}) is not present in table "t".',
            TAKEN + '(***) is not present in table "t".',
        ),
        (
            TAKEN + '({v}) is still referenced from table "t".',
            TAKEN + '(***) is still referenced from table "t".',
        ),
        (
            TAKEN + '({v}) is referenced from table "t".',
            TAKEN + '(***) is referenced from table "t".',
        ),
        (EXCLUDED, EXCLUDED.replace("{v}", "***")),
        (
            "DETAIL:  Partition key of the failing row contains (at) = ({v}).",
            "DETAIL:  Partition key of the failing row contains (at) = (***).",
        ),
    ],
)
@pytest.mark.parametrize("after", ["", "\n", "\nHINT:  keep", "\nCONTEXT:  keep", CHAIN])
def test_the_scrubber_removes_the_values_of_a_row(detail, expected, after):
    head = 'violates constraint "t_name_key"\n'
    clean = scrub_error_text(head + detail.replace("{v}", ROW_VALUE) + after)
    assert clean == head + expected + after
    assert scrub_error_text(clean) == clean  # the log handler scrubs it a second time


@pytest.mark.parametrize("start", [ROW + "(1, ", TAKEN + "(", EXCLUDED.split("{v}")[0]])
def test_a_detail_without_a_known_end_is_cut_to_the_end_of_the_text(start):
    for text in (start + ROW_VALUE, repr(ValueError(start + ROW_VALUE + ") and then words"))):
        clean = scrub_error_text(text)
        assert not any(part in clean for part in ("zq1", "zq2", "zq3")), clean


@pytest.mark.parametrize("tail", [").", ").\n", ").\nHINT:  keep"])
def test_the_values_of_a_row_are_removed_from_the_repr_of_an_exception(tail):
    clean = scrub_error_text(repr(ValueError(ROW + "(1, zqsecret" + tail)))
    assert "zqsecret" not in clean and "Failing row contains (***)." in clean


RULES = {
    "not-null": [
        "CREATE TEMP TABLE cq_t (name text, size int NOT NULL)",
        "INSERT INTO cq_t VALUES (%(v)s, NULL)",
    ],
    "check": [
        "CREATE TEMP TABLE cq_t (name text, size int CONSTRAINT cq_size CHECK (size > 0))",
        "INSERT INTO cq_t VALUES (%(v)s, -1)",
    ],
    "unique": [
        "CREATE TEMP TABLE cq_t (name text CONSTRAINT cq_name UNIQUE)",
        "INSERT INTO cq_t VALUES (%(v)s), (%(v)s)",
    ],
    "foreign key": [
        "CREATE TEMP TABLE cq_p (name text PRIMARY KEY)",
        "CREATE TEMP TABLE cq_t (name text REFERENCES cq_p)",
        "INSERT INTO cq_t VALUES (%(v)s)",
    ],
    "still referenced": [
        "CREATE TEMP TABLE cq_p (name text PRIMARY KEY)",
        "CREATE TEMP TABLE cq_t (name text REFERENCES cq_p)",
        "INSERT INTO cq_p VALUES (%(v)s)",
        "INSERT INTO cq_t VALUES (%(v)s)",
        "DELETE FROM cq_p WHERE name = %(v)s",
    ],
    "exclusion": [
        "CREATE TEMP TABLE cq_t (name text, EXCLUDE USING hash (name WITH =))",
        "INSERT INTO cq_t VALUES (%(v)s), (%(v)s)",
    ],
    "partition": [
        "CREATE TEMP TABLE cq_t (name text) PARTITION BY LIST (name)",
        "INSERT INTO cq_t VALUES (%(v)s)",
    ],
}


@pytest.mark.parametrize("rule", RULES)
def test_a_real_database_error_keeps_no_value_in_row_log_or_answer(rule, monkeypatch, caplog):
    def fail(*args, **kwargs):
        with transaction.atomic(), connection.cursor() as cursor:
            for sql in RULES[rule]:
                cursor.execute(sql, {"v": ROW_VALUE})

    monkeypatch.setattr(search.SearchView, "get", fail)
    with caplog.at_level(logging.ERROR):
        response = session_client(make_user("ann")).get(SEARCH)
    body = response.json()
    row = ServerError.objects.get(pk=body["error_id"])
    logged = "\n".join(
        r.getMessage() for r in caplog.records if r.name == "base.audit.server_errors"
    ) + "\n".join(f"{c.msg} {c.exc_text}" for c in map(ScrubFilter().filter, list(caplog.records)))
    assert response.status_code == 500 and "cq_" in row.message and "DETAIL" in row.message
    for text in (row.message, row.traceback, body["traceback"], logged):
        assert not any(part in text for part in ("zq1", "zq2", "zq3")), text
