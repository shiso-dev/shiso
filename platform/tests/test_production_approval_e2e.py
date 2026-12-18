"""In the built browser app: approving production asks for the two-step code on the dialog."""

import pytest
from allauth.mfa.models import Authenticator
from playwright.sync_api import expect

from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.outbox_helpers import committed
from fleet.operations import services
from fleet.operations.models import Approval

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def test_the_approve_dialog_for_production_asks_for_the_code(page, live_server, ui_world):
    admin = ui_world["users"]["administrator"]
    Authenticator.objects.filter(user=admin).delete()
    secret = add_totp(admin)  # this test needs the secret to type a real code
    op = services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": ui_world["prod"].pk}],
        arguments={"message": "Production proof"},
        idempotency_key="prod-code-e2e",
    )[0]
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/operations/{op.pk}")
    settled(page)
    page.get_by_role("button", name="Approve", exact=True).click()
    dialog = page.get_by_role("dialog", name="Approve operation")
    dialog.wait_for()
    field = dialog.get_by_role("textbox", name="Two-step code")
    expect(field).to_have_attribute("autocomplete", "one-time-code")
    dialog.get_by_role("button", name="Approve", exact=True).click()  # no code yet
    expect(dialog.get_by_text("Enter your two-step code")).to_be_visible()
    assert Approval.objects.count() == 0
    with clock():
        field.fill(code_at(secret))
        dialog.get_by_role("button", name="Approve", exact=True).click()
        expect(dialog).to_have_count(0)
    assert Approval.objects.count() == 1
