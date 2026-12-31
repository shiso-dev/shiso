"""Signed orders on SHISO's side (docs/protocol/statement-v1.md). The Go verifier of the agent
reads the same vectors (agent/internal/statement)."""

import base64
import json
import logging
import threading
from datetime import datetime
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.db import IntegrityError, connection, connections, transaction

from base.accounts.models import User
from base.audit.models import AuditEvent
from base.tenancy.models import Client, Environment, Project
from base.tests.authority_helpers import api_as
from base.tests.invitations_grants_helpers import make_admin
from base.vault import services as vault
from base.vault.models import Secret
from fleet.agents import protocol
from fleet.agents.models import Host
from server_config import services
from server_config.models import LastNumber

pytestmark = pytest.mark.django_db

VECTORS = json.loads(
    (
        Path(settings.BASE_DIR).parent / "docs" / "protocol" / "vectors" / "statements.json"
    ).read_text("utf-8")
)
CASES = {case["id"]: case for case in VECTORS["cases"]}
# SHISO signs with its own clock, so a number ahead of it comes from no order of its own.
SIGNED_BY_SHISO = [
    case
    for case in CASES.values()
    if case["error"] is None
    and "keys" not in case["server"]
    and case["id"] != "a-number-exactly-70-minutes-ahead"
]
REMOVED = object()  # the field is not in the order
SEED = bytes.fromhex(VECTORS["keys"]["shiso"]["test_only_seed_hex"])
NOON = datetime.fromisoformat("2026-10-21T12:00:00Z").timestamp()
SET_BY_SIGN = ("version", "number", "expires_at")


@pytest.fixture
def clock(monkeypatch):
    now = {"now": NOON}
    monkeypatch.setattr(protocol, "now", lambda: now["now"])
    return now


def make_environment(pk: int) -> Environment:
    client = Client.objects.create(name=f"Acme {pk}", slug=f"acme-{pk}")
    project = Project.objects.create(client=client, name="ERP")
    return Environment.objects.create(
        pk=pk, project=project, client=client, name="prod", kind="production"
    )


@pytest.fixture
def ready(clock):
    """The environment of the vectors, their key and their clock."""
    vault.store(None, services.KEY_NAME, base64.b64encode(SEED).decode())
    return make_environment(41)


def order(case_id: str = "production-with-code", **changes: Any) -> dict[str, Any]:
    """What a caller of `sign` gives."""
    whole = json.loads(CASES[case_id]["text"])
    return {**{k: v for k, v in whole.items() if k not in SET_BY_SIGN}, **changes}


def make_server(name: str = "db-1", machine_id: str | None = None) -> Host:
    machine_id = machine_id or order()["machine_id"]
    admin = User.objects.filter(username="server-boss").first() or make_admin("server-boss")
    return Host.objects.create(name=name, machine_id=machine_id, created_by=admin)


def server_order(**changes: Any) -> dict[str, Any]:
    """An order for a service of the whole server: `sign` is told which server, never a 0."""
    given = order("setup-of-a-web-proxy", **changes)
    del given["environment"]
    return given


def number_of(signed: services.Signed) -> int:
    return int(json.loads(signed.text)["number"])


# --- the same vectors as the server ----------------------------------------------------------


def would_sign(text: str) -> bool:
    try:
        value = protocol.parse_json(text.encode())
    except protocol.ProtocolError:
        return False
    return (
        protocol.canonical_json(value).decode() == text
        and services.statement_problem(value) is None
    )


@pytest.mark.parametrize("case", CASES.values(), ids=CASES)
def test_shiso_and_the_server_agree_on_what_a_statement_is(case):
    assert would_sign(case["text"]) is case["well_formed"]
    if case["error"] is None:
        assert case["well_formed"]  # nothing the server accepts is refused here


@pytest.mark.parametrize("case", SIGNED_BY_SHISO, ids=lambda case: case["id"])
def test_sign_gives_the_text_and_signature_the_server_accepts(case, ready):
    if json.loads(case["text"])["environment"] == 0:
        given = order(case["id"])
        del given["environment"]
        signed = services.sign(given, server=make_server())
    else:
        signed = services.sign(order(case["id"]))
    assert signed.text == case["text"]
    assert signed.signature == case["signature"]


def test_the_public_key_checks_the_signature_and_the_prefix_is_part_of_it(ready):
    assert services.public_key() == VECTORS["keys"]["shiso"]["public_key_base64"]
    signed = services.sign(order())
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(services.public_key()))
    signature = base64.b64decode(signed.signature)
    key.verify(signature, (VECTORS["prefix"] + signed.text).encode())
    with pytest.raises(InvalidSignature):
        key.verify(signature, signed.text.encode())


# --- only a complete order -------------------------------------------------------------------


# --- update_minutes: 0 without modules, else 1 to 1440 ----------------------------------------


@pytest.mark.parametrize(
    "modules, minutes, ok",
    [
        (True, 1, True),
        (True, 120, True),
        (True, 1440, True),
        (False, 0, True),
        (True, 0, False),
        (False, 1, False),
        (True, 1441, False),
        (True, -1, False),
        (True, "120", False),
        (True, 1.5, False),
        (True, True, False),
        (False, False, False),
        (False, None, False),
        (True, REMOVED, False),
        (False, REMOVED, False),
    ],
)
def test_shiso_holds_the_limits_of_the_update_minutes(modules, minutes, ok):
    value = json.loads(CASES["production-with-code"]["text"])
    deploy = value["deploy"]
    if not modules:
        deploy["modules"] = []
    deploy["update_minutes"] = minutes
    if minutes is REMOVED:
        del deploy["update_minutes"]
    assert (services.statement_problem(value) is None) is ok


@pytest.mark.parametrize(
    "case_id, ok, minutes",
    [
        ("production-with-code", True, 120),
        ("update-minutes-one", True, 1),
        ("update-minutes-a-day", True, 1440),
        ("no-backup-no-modules", True, 0),
        ("modules-without-update-minutes", False, 0),
        ("update-minutes-without-modules", False, 1),
        ("update-minutes-over-a-day", False, 1441),
        ("update-minutes-negative", False, -1),
        ("update-minutes-as-text", False, "120"),
        ("without-deploy.update_minutes", False, REMOVED),
    ],
)
def test_the_shared_vectors_hold_the_limits_of_the_update_minutes(case_id, ok, minutes):
    assert case_id in CASES, f"no vector {case_id}"
    case = CASES[case_id]
    assert (case["error"] is None, case["well_formed"]) == (ok, ok)
    assert json.loads(case["text"])["deploy"].get("update_minutes", REMOVED) == minutes


def places(document: dict[str, Any], above: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    out = []
    for name, value in document.items():
        out.append((*above, name))
        if isinstance(value, dict):
            out += places(value, (*above, name))
    return out


@pytest.mark.parametrize("place", places(order()), ids=".".join)
def test_a_missing_field_is_an_error_never_a_default(place, ready):
    services.sign(order())  # complete: signed
    incomplete = json.loads(json.dumps(order()))
    holder = incomplete
    for name in place[:-1]:
        holder = holder[name]
    del holder[place[-1]]
    before = LastNumber.objects.get(environment=ready).number
    with pytest.raises(services.StatementRefused):
        services.sign(incomplete)
    assert LastNumber.objects.get(environment=ready).number == before


@pytest.mark.parametrize("field", [*SET_BY_SIGN, "note"])
def test_a_field_that_is_not_the_caller_s_is_refused(field, ready):
    genuine = json.loads(CASES["production-with-code"]["text"])
    with pytest.raises(services.StatementRefused):
        services.sign(order(**{field: genuine.get(field, "x")}))
    assert not LastNumber.objects.exists()


@pytest.mark.parametrize(
    "case_id",
    [
        "production-by-a-person-without-code",
        "rule-changes-the-add-ons-folders",
        "rule-goes-back",
        "any-enterprise",
        "setup-of-a-development-without-code",
        "setup-by-rule",
        "a-deploy-inside-a-setup",
        "setup-of-another-unit-than-its-service",
    ],
)
def test_shiso_does_not_sign_what_every_server_refuses(case_id, ready):
    with pytest.raises(services.StatementRefused):
        services.sign(order(case_id))


def test_an_order_larger_than_a_server_reads_is_not_signed(ready):
    deploy = {**order()["deploy"], "modules": [f"module_{i:05}" for i in range(6000)]}
    with pytest.raises(services.StatementRefused):
        services.sign(order(deploy=deploy))


def test_an_environment_that_does_not_exist_gets_no_signature(ready):
    with pytest.raises(Environment.DoesNotExist):
        services.sign(order(environment=999_999))


# --- the number -----------------------------------------------------------------------------


def test_each_number_is_higher_than_the_last_also_when_the_clock_stands_still_or_goes_back(
    ready, clock
):
    numbers = [number_of(services.sign(order())) for _ in range(3)]
    clock["now"] = NOON - 86_400
    numbers.append(number_of(services.sign(order())))
    clock["now"] = NOON + 60
    numbers.append(number_of(services.sign(order())))
    first = int(NOON * 1000)
    assert numbers == [first, first + 1, first + 2, first + 3, first + 60_000]


def test_after_shiso_itself_is_set_back_the_next_number_is_still_higher(ready, clock):
    yesterday = number_of(services.sign(order()))
    clock["now"] = NOON + 86_400
    last_accepted = number_of(services.sign(order()))
    LastNumber.objects.update(number=yesterday)  # yesterday's backup is put back
    clock["now"] = NOON + 90_000
    assert number_of(services.sign(order())) > last_accepted


def test_environments_do_not_share_numbers(ready):
    make_environment(42)
    first = number_of(services.sign(order()))
    assert number_of(services.sign(order(environment=42))) == first


def test_a_service_of_the_server_has_a_number_of_its_own(ready, clock):
    one, other = make_server(), make_server("db-2", "f" * 32)
    first = number_of(services.sign(server_order(), server=one))
    again = number_of(services.sign(server_order(), server=one))
    second = number_of(services.sign(server_order(machine_id="f" * 32), server=other))
    assert (again, second) == (first + 1, first)
    assert number_of(services.sign(order())) == first
    assert LastNumber.objects.filter(server=one, environment=None, number=again).count() == 1


def test_an_order_for_the_server_names_the_server(ready):
    server, other = make_server(), make_server("db-2", "f" * 32)
    with pytest.raises(services.StatementRefused):
        services.sign(order("setup-of-a-web-proxy"))  # a 0 that could mean any server
    with pytest.raises(services.StatementRefused):
        services.sign(order("setup-of-a-web-proxy"), server=server)
    with pytest.raises(services.StatementRefused):
        services.sign(server_order(), server=other)
    with pytest.raises(services.StatementRefused):
        services.sign(order(), server=server)
    assert not LastNumber.objects.exists()


def test_a_last_number_belongs_to_one_environment_or_one_server(ready):
    for owner in ({}, {"environment": ready, "server": make_server()}):
        with pytest.raises(IntegrityError), transaction.atomic():
            LastNumber.objects.create(number=1, **owner)


def test_an_order_lasts_sixty_minutes(ready, clock):
    clock["now"] = NOON + 1.9
    assert json.loads(services.sign(order()).text)["expires_at"] == "2026-10-21T13:00:01Z"


@pytest.mark.django_db(transaction=True)
def test_two_orders_at_the_same_moment_get_two_numbers(ready):
    numbers: list[int] = []
    start = threading.Barrier(4)

    def work():
        try:
            start.wait(10)
            numbers.extend(number_of(services.sign(order())) for _ in range(5))
        finally:
            connections.close_all()

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(numbers) == 20 and len(set(numbers)) == 20


# --- the key --------------------------------------------------------------------------------


def key_migration() -> Any:
    return import_module("server_config.migrations.0002_signing_key")


def tie_key(editor: Any) -> None:
    import_module("server_config.migrations.0003_signing_key_name").tie_key(apps, editor)


def test_installing_makes_one_key_and_uninstalling_takes_it_away():
    Secret.objects.filter(name=services.KEY_NAME).delete()
    with connection.schema_editor() as editor:
        key_migration().make_key(apps, editor)
        tie_key(editor)
        first = services.public_key()
        assert len(base64.b64decode(first)) == 32
        key_migration().remove_key(apps, editor)
        assert not Secret.objects.filter(name=services.KEY_NAME).exists()
        key_migration().make_key(apps, editor)
        tie_key(editor)
    assert services.public_key() != first
    assert Secret.objects.filter(name=services.KEY_NAME).count() == 1


def test_a_key_that_is_there_stays_when_the_migration_runs_again():
    """After a partly restored database. Every server would refuse another key."""
    first = services.public_key()
    with connection.schema_editor() as editor:
        key_migration().make_key(apps, editor)
    assert services.public_key() == first


def test_without_a_key_nothing_is_signed_and_no_key_is_made(ready):
    Secret.objects.filter(name=services.KEY_NAME).delete()
    for call in (services.public_key, lambda: services.sign(order())):
        with pytest.raises(Secret.DoesNotExist):
            call()
    assert not Secret.objects.filter(name=services.KEY_NAME).exists()
    assert not LastNumber.objects.exists()


def spellings(seed: bytes) -> list[str]:
    ciphertext = Secret.objects.get(name=services.KEY_NAME).ciphertext
    return [base64.b64encode(seed).decode(), seed.hex(), repr(seed), ciphertext]


def test_the_private_key_is_in_no_answer_log_audit_row_or_error(clock, caplog):
    seed = Ed25519PrivateKey.generate().private_bytes_raw()
    make_environment(41)
    with caplog.at_level(logging.DEBUG):
        vault.store(None, services.KEY_NAME, base64.b64encode(seed).decode())
        signed = services.sign(order())
        with pytest.raises(services.StatementRefused) as refused:
            services.sign(order(kind="shell"))
        admin = api_as(make_admin("key-boss"))
        pk = Secret.objects.get(name=services.KEY_NAME).pk
        base = "/api/v1/models/vault.secret/"
        answers = [admin.get(base), admin.get(f"{base}{pk}"), admin.get(base, {"search": "shiso"})]
        answers.append(admin.get("/api/v1/models/audit.auditevent/"))
    audit_rows = serializers.serialize("json", AuditEvent.objects.all())
    seen = [
        signed.text, signed.signature, services.public_key(), caplog.text, audit_rows,
        str(refused.value), repr(refused.value), *(a.content.decode() for a in answers),
    ]  # fmt: skip
    for secret in spellings(seed):
        assert not [text for text in seen if secret in text]
    assert answers[1].status_code == 404
    assert services.KEY_NAME not in answers[0].content.decode()


def test_an_error_names_the_place_not_the_value(ready):
    deploy = {**order()["deploy"], "databases": ["PLANTED value"]}
    with pytest.raises(services.StatementRefused) as refused:
        services.sign(order(deploy=deploy))
    assert "databases" in str(refused.value) and "PLANTED" not in str(refused.value)
