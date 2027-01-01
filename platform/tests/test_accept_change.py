"""Accepting a change of an Odoo service accepts the one the page showed, and a service that is
gone is not called the same one."""

# ruff: noqa: F811
from typing import Any

import pytest

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from discovery.models import DriftProposal, Resource
from tests.test_planned_stops import Odoo
from tests.test_service_buttons import RESOURCES, answering, buttons, get, service_of
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db

CHANGED = "This changed meanwhile. Read it again."
OLD = "/etc/odoo/old.conf"


def moved_service(world: Any) -> Resource:
    odoo = Odoo(world)
    answering(odoo)
    service = service_of(odoo)
    service.attributes = {**service.attributes, "config_path": OLD}
    service.save(update_fields=["attributes"])
    return service


def proposal(service: Resource, changes: dict[str, Any]) -> DriftProposal:
    return DriftProposal.objects.create(resource=service, scan=service.last_scan, changes=changes)


def path_to(service: Resource, to: str) -> DriftProposal:
    return proposal(service, {"config_path": {"from": OLD, "to": to}})


def accept(user: Any, service: Resource, **body: Any) -> Any:
    url = f"{RESOURCES}/{service.pk}/actions/accept_change"
    return api_as(user).post(url, body, format="json")


def untouched(service: Resource, *proposals: DriftProposal) -> None:
    service.refresh_from_db()
    assert service.attributes["config_path"] == OLD and service.state == "adopted"
    for one in proposals:
        one.refresh_from_db()
        assert one.state != "accepted"


def test_a_newer_change_than_the_one_shown_accepts_nothing(world: Any) -> None:
    service, boss = moved_service(world), make_admin()
    read = path_to(service, "/etc/odoo/new.conf")
    shown = get(boss, f"{RESOURCES}/{service.pk}")["open_change_id"]
    assert shown == read.pk
    newer = path_to(service, "/etc/odoo/other.conf")
    response = accept(boss, service, change=shown)
    assert response.status_code == 409, response.content
    assert CHANGED in response.content.decode()
    untouched(service, read, newer)
    assert accept(boss, service, change=newer.pk).status_code == 200


def test_a_change_that_is_closed_meanwhile_accepts_nothing(world: Any) -> None:
    service, boss = moved_service(world), make_admin()
    read = path_to(service, "/etc/odoo/new.conf")
    DriftProposal.objects.filter(pk=read.pk).update(state="rejected")
    response = accept(boss, service, change=read.pk)
    assert response.status_code == 409, response.content
    assert CHANGED in response.content.decode()
    untouched(service, read)


def test_which_change_was_shown_has_to_be_said(world: Any) -> None:
    service, boss = moved_service(world), make_admin()
    read = path_to(service, "/etc/odoo/new.conf")
    assert accept(boss, service).status_code == 400
    untouched(service, read)


def vanished(service: Resource) -> DriftProposal:
    """What a scan leaves when it does not find an adopted service any more."""
    service.status = {**service.status, "missing": True}
    service.save(update_fields=["status"])
    return proposal(service, {"present": {"from": True, "to": False}})


def offered_words(record: dict[str, Any]) -> list[str]:
    """The labels of the "accept_change" buttons whose condition this record meets."""

    def meets(domain: list[Any]) -> bool:
        """A domain in Odoo's prefix form; terms left over are joined by "and"."""
        terms = iter(domain)

        def one(term: Any) -> bool:
            if term == "!":
                return not one(next(terms))
            if term in ("&", "|"):
                left, right = one(next(terms)), one(next(terms))
                return (left and right) if term == "&" else (left or right)
            field, operator, value = term
            held: bool = (record[field] == value) == (operator == "=")
            return held

        return all([one(term) for term in terms])

    return [
        node["label"]
        for node in buttons("discovery.Resource")
        if node["action"] == "accept_change" and meets(node["visible"])
    ]


def test_a_service_that_is_gone_is_marked_as_gone_and_not_called_the_same(world: Any) -> None:
    service, boss = moved_service(world), make_admin()
    gone = vanished(service)
    record = get(boss, f"{RESOURCES}/{service.pk}")
    assert offered_words(record) == ["Mark as gone"]
    assert accept(boss, service, change=gone.pk).status_code == 200
    service.refresh_from_db()
    assert service.state == "gone"


def test_a_service_that_is_found_again_is_not_marked_as_gone(world: Any) -> None:
    service, boss = moved_service(world), make_admin()
    gone = vanished(service)
    service.status = {k: v for k, v in service.status.items() if k != "missing"}
    service.save(update_fields=["status"])
    assert offered_words(get(boss, f"{RESOURCES}/{service.pk}")) == []
    assert accept(boss, service, change=gone.pk).status_code == 409
    untouched(service, gone)


def test_a_change_that_no_longer_fits_keeps_its_button(world: Any) -> None:
    service, boss = moved_service(world), make_admin()
    path_to(service, "/etc/odoo/new.conf")
    service.attributes = {**service.attributes, "config_path": "/etc/odoo/third.conf"}
    service.save(update_fields=["attributes"])
    record = get(boss, f"{RESOURCES}/{service.pk}")
    assert offered_words(record) == ["Accept this change"]
    assert not record["actions"]["accept_change"]["allowed"]


def test_a_changed_service_is_offered_as_the_same_one(world: Any) -> None:
    service, boss = moved_service(world), make_admin()
    path_to(service, "/etc/odoo/new.conf")
    assert offered_words(get(boss, f"{RESOURCES}/{service.pk}")) == ["Accept this change"]
