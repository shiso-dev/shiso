"""The page frame's server half: who is offered New, why creating is refused, and the pages that
answer 404."""

import pytest
from django.test import Client as WebClient

from base.accounts.models import Grant, Role, User
from base.tests.mfa_helpers import add_totp
from base.tests.outbox_helpers import committed
from base.view_engine.declarations import Input, walk
from base.view_engine.registry import declarations

from .test_u4a_e2e import ui_world as ui_world

pytestmark = [committed]


def web(user: User) -> WebClient:
    add_totp(user)  # everyone has two-step sign-in, or only the set-up answers
    client = WebClient()
    client.force_login(user)
    return client


def one_project(ui_world, role: str) -> User:
    user = User.objects.create(username=f"frame-{role}")
    Grant.objects.create(
        user=user, role=Role.objects.get(key=role), project=ui_world["prod"].project
    )
    return user


def reader(ui_world) -> User:
    """Sees one project and may add nothing."""
    return one_project(ui_world, "operations")


def consultant(ui_world) -> User:
    """Sees one project and may add clients and projects."""
    return one_project(ui_world, "functional_consultant")


def offered(user: User) -> dict[str, bool]:
    """route -> whether the list shows New, menu items and the lists opened from them."""
    found: dict[str, bool] = {}
    for app in web(user).get("/api/v1/navigation", {"version": 2}).json()["apps"]:
        for item in app["items"]:
            found[item["route"]] = item["action"].get("creates", False)
            for child in item["action"].get("child_lists", []):
                found[child["route"]] = child["creates"]
    return found


def test_the_menu_offers_new_only_to_a_person_who_may_use_it(ui_world):
    admin = offered(ui_world["users"]["administrator"])
    assert admin["/projects"] and admin["/clients"]
    other = offered(reader(ui_world))
    assert other["/projects"] is False
    assert other["/clients"] is False


@pytest.mark.parametrize("model", ["roles", "alert-rules"])
def test_a_model_nobody_creates_does_not_blame_the_role(ui_world, model):
    views = web(ui_world["users"]["administrator"]).get(f"/api/v1/views/{model}").json()
    assert views["create"]["allowed"] is False
    assert "role" not in views["create"]["reason"].lower().split()


def test_a_role_that_may_not_create_is_still_told_so(ui_world):
    views = web(reader(ui_world)).get("/api/v1/views/projects").json()
    assert views["create"]["reason"] == (
        "Only people with the permission Add clients and projects can add one."
    )


def test_signed_out_an_unknown_account_address_is_a_styled_page(db):
    response = WebClient().get("/accounts/nothing-here/")
    assert response.status_code == 404
    page = response.content.decode()
    assert "auth-card" in page and "Page not found" in page


@pytest.mark.parametrize("who", ["administrator", "reader"])
def test_the_menu_and_the_page_agree_on_who_gets_new(ui_world, who):
    user = ui_world["users"]["administrator"] if who == "administrator" else reader(ui_world)
    client = web(user)
    listed = offered(user)
    for declaration in declarations().values():
        if declaration.route not in listed:
            continue
        views = client.get(f"/api/v1/views/{declaration.route[1:]}").json()
        has_input = any(isinstance(node, Input) for node in walk(declaration.form))
        assert listed[declaration.route] == (views["create"]["allowed"] and has_input), (
            declaration.route
        )
