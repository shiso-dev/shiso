"""What a person types into a form that has just opened stays in the field they typed it in.

The form gives its first field the focus one frame after it is drawn. On a busy computer that frame
comes late: here it comes when the person has clicked a field and not typed yet."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tenancy.models import Client, ClientContact
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.outbox_helpers import committed

from .test_envlists_repair_e2e import EDIT, SLOW, press, sign_in
from .test_u5b_e2e import settled
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
ROLE = {"name": "Row 1 Role at the client"}
# While `frames` is a list, what the page asked for the next frame waits in it.
FRAMES = """const next = window.requestAnimationFrame.bind(window);
window.requestAnimationFrame = (f) => (window.frames_ ? window.frames_.push(f) : next(f));"""
HOLD = "() => { window.frames_ = []; }"
RELEASE = """() => { const held = window.frames_; window.frames_ = null;
held.forEach((f) => f(performance.now())); return held.length; }"""


def client_page(page: Any, live_server: Any, path: str = "") -> Client:
    client = Client.objects.create(name="Gamma Traders", slug="gamma")
    ClientContact.objects.create(
        client=client, name="Sana Khan", email="sana@gamma.test", role="Finance lead"
    )
    page.add_init_script(FRAMES)
    sign_in(page, live_server, path or f"/clients/{client.pk}", (1440, 900))
    settled(page)
    return client


def replace_late(page: Any, field: Any, words: str) -> None:
    """Click the field, then comes the frame, then the letters."""
    expect(field).to_be_visible(timeout=SLOW)
    page.wait_for_timeout(300)  # the form has asked for its frame
    field.click()
    assert page.evaluate(RELEASE) > 0
    page.keyboard.press("ControlOrMeta+A")
    page.keyboard.type(words)


def test_edit_leaves_the_field_the_person_clicked(page, live_server, world):  # noqa: F811
    client = client_page(page, live_server)
    page.evaluate(HOLD)
    press(page, page.get_by_role("button", **EDIT))
    replace_late(page, page.get_by_role("textbox", **ROLE), "Finance director")
    expect(page.get_by_role("textbox", **ROLE)).to_have_value("Finance director")
    press(page, page.get_by_role("button", name="Save changes", exact=True))
    expect(page.get_by_role("button", **EDIT)).to_be_visible(timeout=SLOW)
    client.refresh_from_db()
    assert (client.name, client.contacts.get().role) == ("Gamma Traders", "Finance director")


def test_a_new_form_leaves_the_field_the_person_clicked(page, live_server, world):  # noqa: F811
    client_page(page, live_server, "/clients")
    page.evaluate(HOLD)
    press(page, page.get_by_role("button", name="New", exact=True))
    city = page.get_by_role("textbox", name="City")
    replace_late(page, city, "Karachi")
    expect(city).to_have_value("Karachi")
    expect(page.get_by_role("textbox", name="Name", exact=True)).to_have_value("")
