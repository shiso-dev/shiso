"""Branches that had no test before quality packet 2 split their functions into steps.

Each test names the behaviour, not the helper, so it passes on the code before and after the split:
manifest refusals, the ssh client check, filter-value rules, extension and registry refusals,
adoption input checks, the idempotency rollback, and production-first attention order.
"""

import ast
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate

from base.accounts.idempotency import idempotent
from base.accounts.models import IdempotencyRecord
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.view_engine.conditions import validate_conditions
from discovery import adoption
from discovery.tests.discovery_adoption_helpers import Ctx, res
from fleet.operations.models import Operation, OperationTarget
from fleet.tests.agents_helpers import make_operation
from fleet.tests.test_ssh_install import identity as identity
from fleet.tests.test_ssh_install import options
from fleet.tests.test_ssh_install import token_on_stdin as token_on_stdin
from tests.test_modules import load, make_module

# --- manifests ---------------------------------------------------------------------------------


def rewrite(folder: Path, change: dict[str, Any], drop: tuple[str, ...] = ()) -> None:
    file = folder / "__manifest__.py"
    manifest = ast.literal_eval(file.read_text())
    manifest.update(change)
    for key in drop:
        del manifest[key]
    file.write_text(repr(manifest))


MANIFEST_REFUSALS = {
    "a manifest that is not a dict": (
        lambda f: (f / "__manifest__.py").write_text("[1]"),
        "one dict",
    ),
    "a name that differs from the folder": (lambda f: rewrite(f, {"name": "other"}), "must match"),
    "an unsupported contract": (
        lambda f: rewrite(f, {"contract": 2}),
        "unsupported manifest contract",
    ),
    "a version that is not dotted": (lambda f: rewrite(f, {"version": "x"}), "must look like"),
    "depends that is not a list": (
        lambda f: rewrite(f, {"depends": "base"}),
        "depends must be a list",
    ),
    "data that is not a list": (lambda f: rewrite(f, {"data": "a.xml"}), "data must be a list"),
    "apps that is not a list": (lambda f: rewrite(f, {"apps": "x"}), "apps must be a list"),
    "no apps and no app folder": (lambda f: (f / "apps.py").unlink(), "lists no apps"),
}


@pytest.mark.parametrize("case", MANIFEST_REFUSALS)
def test_a_broken_manifest_is_refused_and_names_the_module(tmp_path, case):
    change, message = cast(Any, MANIFEST_REFUSALS[case])
    folder = cast(Any, make_module)(tmp_path, "alpha")
    change(folder)
    with pytest.raises(Exception, match=r"alpha") as caught:
        load(tmp_path)
    assert message in str(caught.value), case


# --- ssh_install -------------------------------------------------------------------------------


def test_the_command_stops_when_the_ssh_client_is_not_installed(identity):
    from django.core.management import call_command
    from django.core.management.base import CommandError

    with patch("shutil.which", return_value=None):
        with pytest.raises(CommandError, match="ssh client is not installed"):
            call_command("ssh_install", **options(identity))


# --- filter values -----------------------------------------------------------------------------


def option(kind: str, **override: Any) -> dict[str, Any]:
    return {
        "key": "f", "label": "F", "type": kind, "operators": ["=", "in"], "nullable": False,
        "max_length": None, "choices": [], **override,
    }  # fmt: skip


def refusal(domain: list[Any], *options: dict[str, Any]) -> str:
    with pytest.raises(ValidationError) as caught:
        validate_conditions(domain, list(options))
    detail: Any = caught.value.detail
    return str(detail["domain"])


def test_a_number_may_be_a_whole_number_or_a_decimal_but_not_text():
    validate_conditions([["f", "=", 1.5]], [option("number")])
    assert "must have type number" in refusal([["f", "=", "1.5"]], option("number"))


def test_a_uuid_must_be_well_formed():
    validate_conditions([["f", "=", "12345678-1234-5678-1234-567812345678"]], [option("uuid")])
    assert refusal([["f", "=", "nope"]], option("uuid"))


def test_null_needs_a_nullable_field():
    validate_conditions([["f", "=", None]], [option("string", nullable=True)])
    assert "must have type string" in refusal([["f", "=", None]], option("string"))


def test_a_text_value_may_not_exceed_the_field_length():
    validate_conditions([["f", "=", "abc"]], [option("string", max_length=3)])
    assert "must have type string" in refusal([["f", "=", "abcd"]], option("string", max_length=3))


def test_a_condition_takes_at_most_100_values():
    assert "at most 100 values" in refusal([["f", "in", list(range(101))]], option("integer"))


def test_a_custom_filter_has_a_size_limit():
    wide = [["f", "in", ["x" * 100] * 100]]
    assert "too large" in refusal(wide, option("string"))


# --- adoption ----------------------------------------------------------------------------------


@pytest.mark.django_db
def test_an_adoption_change_takes_an_object_and_a_person_who_may_adopt():
    c = Ctx()
    runtime = res("runtime", "odoo19.service")
    with pytest.raises(DjangoValidationError, match="Expected an object"):
        adoption.change_resource(c.admin, runtime.pk, "accept", ["not", "an", "object"])
    with pytest.raises(Exception, match="adopt") as caught:
        adoption.change_resource(make_user("nobody"), runtime.pk, "accept", {})
    assert type(caught.value).__name__ == "PermissionDenied"


# --- idempotency -------------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_response_that_is_not_a_success_is_not_remembered_and_runs_again():
    calls: list[int] = []

    class View:
        @idempotent(required=True)
        def post(self, request: Any) -> Response:
            calls.append(1)
            return Response({"detail": "no"}, status=400)

    admin = make_admin("q2-idem")
    from rest_framework.parsers import JSONParser

    for _ in range(2):
        raw = APIRequestFactory().post("/x", {"a": 1}, format="json", HTTP_IDEMPOTENCY_KEY="k1")
        force_authenticate(raw, user=admin)
        View().post(Request(raw, parsers=[JSONParser()]))
    assert len(calls) == 2 and IdempotencyRecord.objects.count() == 0


@pytest.mark.django_db
def test_an_integrity_failure_that_is_not_the_key_race_is_raised():
    class View:
        @idempotent(required=True)
        def post(self, request: Any) -> Response:
            return Response({})

    from rest_framework.parsers import JSONParser

    raw = APIRequestFactory().post("/x", {"a": 1}, format="json", HTTP_IDEMPOTENCY_KEY="k2")
    force_authenticate(raw, user=make_admin("q2-idem2"))
    with patch.object(IdempotencyRecord.objects, "create", side_effect=IntegrityError("other")):
        with pytest.raises(IntegrityError, match="other"):
            View().post(Request(raw, parsers=[JSONParser()]))


# --- attention ---------------------------------------------------------------------------------


@pytest.mark.django_db
def test_an_operation_that_targets_production_comes_first_by_urgency():
    client = Client.objects.create(name="Q2", slug="q2")
    project = Project.objects.create(client=client, name="p")

    def waiting(kind: str) -> Operation:
        env = Environment.objects.create(project=project, client=client, name=kind, kind=kind)
        operation = make_operation()
        Operation.objects.filter(pk=operation.pk).update(state="waiting_for_approval")
        OperationTarget.objects.create(operation=operation, target_environment=env, client=client)
        return operation

    staging, production = waiting("staging"), waiting("production")
    api = api_as(make_admin("q2-attention"))
    rows = api.get("/api/v1/attention?ordering=urgency&page_size=100").json()["results"]
    ids = [row["id"] for row in rows if row["kind"] == "waiting_for_approval"]
    assert ids.index(str(production.pk)) < ids.index(str(staging.pk))


@pytest.mark.django_db
def test_failures_come_before_a_production_environment_nobody_checked_yet():
    client = Client.objects.create(name="Q3", slug="q3")
    project = Project.objects.create(client=client, name="p")
    Environment.objects.create(project=project, client=client, name="live", kind="production")
    failed = make_operation()
    Operation.objects.filter(pk=failed.pk).update(state="failed")
    api, walked = api_as(make_admin("q3-attention")), []
    address = "/api/v1/attention?ordering=urgency&page_size=1"  # the order holds across pages
    while address:
        page = api.get(address).json()
        walked += [row["kind"] for row in page["results"]]
        address = page["next"]
    assert walked == ["failed_operation", "unknown_environment"]
