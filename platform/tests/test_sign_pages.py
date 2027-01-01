"""The server-rendered account pages and what "not found" gives away."""

import html
import re
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import pytest
from django.apps import apps
from django.conf import settings
from django.test import Client as WebClient
from django.utils import timezone

from base.accounts import password_checks, services
from base.accounts.models import AccountToken, User
from base.tenancy.models import Environment, Project
from base.tests.invitations_grants_helpers import make_user
from base.tests.m02_world import ensure_roles
from base.tests.setup_admin_helpers import GOOD_PASSWORD
from base.tests.test_password_checks import choose
from base.view_engine.registry import declarations
from fleet.tests.agents_helpers import make_host

from .test_frame_and_trail import consultant, web
from .test_u4a_e2e import ui_world as ui_world

pytestmark = pytest.mark.django_db

REAUTHENTICATE = "/accounts/reauthenticate/"
TWO_STEP = "/accounts/2fa/"
TURN_OFF = f"{TWO_STEP}totp/deactivate/"
SET_UP = f"{TWO_STEP}totp/activate/"
CODES = f"{TWO_STEP}recovery-codes/"
NEW_CODES = f"{CODES}generate/"
# destination -> the line that says what the password is for
PURPOSES = {
    TURN_OFF: r"To turn off two-step sign-in\b",
    SET_UP: r"To set up two-step sign-in\b",
    CODES: r"To (see|show|view|open)\b[^.]{0,30}recovery codes",
    NEW_CODES: r"To [^.]{0,40}new recovery codes",
}


@pytest.fixture(autouse=True)
def roles():
    ensure_roles()


def shown(response: Any) -> str:
    """The words a person reads in the page's content."""
    page = response.content.decode()
    main = page.split("<main", 1)[1].split("</main>", 1)[0].split(">", 1)[1]
    main = re.sub(r"(?s)<(script|style)\b.*?</\1>", " ", main)
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", main)).split())


def signed_in(name: str = "pat") -> WebClient:
    return web(make_user(name))


# Confirm password


@pytest.mark.parametrize("destination", PURPOSES)
def test_confirm_password_says_what_it_is_for(destination):
    page = shown(signed_in().get(REAUTHENTICATE, {"next": destination}))
    assert re.search(PURPOSES[destination], page), page
    others = [other for other in PURPOSES if other != destination]
    assert not [other for other in others if re.search(PURPOSES[other], page)], page


def test_the_new_codes_link_arrives_with_its_purpose():
    client = signed_in()
    refused = client.get(NEW_CODES)
    assert refused.status_code == 302 and REAUTHENTICATE in refused["Location"]
    page = shown(client.get(refused["Location"]))
    assert re.search(PURPOSES[NEW_CODES], page), page


def test_a_wrong_password_keeps_the_purpose():
    address = f"{REAUTHENTICATE}?{urlencode({'next': TURN_OFF})}"
    response = signed_in().post(address, {"password": "not-it", "next": TURN_OFF})
    assert response.status_code == 200
    assert re.search(PURPOSES[TURN_OFF], shown(response)), shown(response)


@pytest.mark.parametrize(
    "address",
    [
        "/projects/ZZ-take-your-money",
        "To send your password to ZZ",
        f"https://evil.example{TURN_OFF}",
        f"//evil.example{TURN_OFF}",
        f"{TURN_OFF}ZZ-evil",
        f"/ZZ-evil{TURN_OFF}",
        f"javascript:alert('{TURN_OFF}')",
        quote("<b>ZZ</b>"),
    ],
)
def test_nothing_from_an_unknown_address_is_shown(address):
    client = signed_in()
    plain = client.get(REAUTHENTICATE)
    assert shown(client.get(REAUTHENTICATE, {"next": address})) == shown(plain)


@pytest.mark.parametrize("path", [REAUTHENTICATE, f"{TWO_STEP}reauthenticate/"])
def test_password_and_code_stand_once(path):
    page = signed_in().get(path, {"next": TURN_OFF}).content.decode()
    assert "<input" in page and "placeholder=" not in page


def test_the_code_step_names_its_field_once():
    user = make_user("stepper")
    client = WebClient()
    client.post("/accounts/login/", {"login": user.username, "password": GOOD_PASSWORD})
    response = client.get(f"{TWO_STEP}authenticate/")
    assert response.status_code == 200
    assert "placeholder=" not in response.content.decode()


# Invitation and set-up: what the password has to be


def link(purpose: str, username: str = "zed.quill-77") -> str:
    user = User.objects.create(username=username, is_active=False, email="zq@example.com")
    raw = services.issue_token(user, AccountToken.Purpose(purpose))
    return f"/{purpose}/{raw}"


def rules(response: Any) -> str:
    """The words that describe the new-password field, which a screen reader reads with it."""
    page = response.content.decode()
    field = re.search(r'<input[^>]*name="new_password1"[^>]*>', page)
    assert field, page
    described = re.search(r'aria-describedby="([^"]+)"', field[0])
    assert described, "the password field has no rules tied to it"
    words = []
    for wanted in described[1].split():
        found = re.search(rf'(?s)<(\w+)[^>]*\bid="{wanted}"[^>]*>(.*?)</\1>', page)
        if found:
            words.append(found[2])
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", " ".join(words))).split())


def sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]


@pytest.mark.parametrize("purpose", ["invite", "setup"])
def test_the_link_page_shows_the_username(purpose):
    assert "zed.quill-77" in shown(WebClient().get(link(purpose)))


@pytest.mark.parametrize("purpose", ["invite", "setup"])
def test_the_password_rules_are_at_most_three_short_sentences(purpose):
    text = rules(WebClient().get(link(purpose)))
    assert 1 <= len(sentences(text)) <= 3, text
    assert all(len(sentence) <= 90 for sentence in sentences(text)), text
    assert "Your password can" not in text, text


# Each configured validator: what the rules on the page must say, a password that breaks it, and
# the code it refuses with. A validator added without an entry here fails the first test below.
RULE_OF = {
    "UserAttributeSimilarityValidator": (
        r"(?i)similar|personal|e-?mail|\bname\b",
        "Vantablackwell1",
        "password_too_similar",
    ),
    "SettingsMinimumLengthValidator": (r"(?i)\b8\b|eight", "q7#Lm2x", "password_too_short"),
    "CommonPasswordValidator": (r"(?i)common", "password123", "password_too_common"),
    "OwnPasswordRules": (r"(?i)shiso", "shisoshiso", "password_own_words"),
}


def configured() -> list[str]:
    return [entry["NAME"].rsplit(".", 1)[1] for entry in settings.AUTH_PASSWORD_VALIDATORS]


def test_every_configured_validator_is_in_the_rules():
    assert not set(configured()) - set(RULE_OF), "a password rule without a sentence"
    text = rules(WebClient().get(link("invite")))
    missing = [name for name in configured() if not re.search(RULE_OF[name][0], text)]
    assert not missing, f"{missing} not said in: {text}"
    assert re.search(r"(?i)leak", text), text


@pytest.mark.parametrize("name", RULE_OF)
def test_no_password_rule_is_dropped(name):
    assert name in configured()
    address = link("invite")
    User.objects.filter(username="zed.quill-77").update(last_name="Vantablackwell")
    _, password, code = RULE_OF[name]
    data = {"new_password1": password, "new_password2": password}
    response = WebClient().post(address, data)
    assert response.status_code == 200
    errors = response.context["form"].errors.as_data()
    assert code in [error.code for found in errors.values() for error in found], errors


def test_a_leaked_password_is_still_refused(monkeypatch):
    monkeypatch.setattr(password_checks, "_is_leaked", lambda password: True)
    data = {"new_password1": GOOD_PASSWORD, "new_password2": GOOD_PASSWORD}
    response = WebClient().post(link("invite"), data)
    assert response.status_code == 200 and "data leak" in shown(response)


def test_the_length_in_the_rules_is_the_setting():
    choose("base.password_min_length", "17")
    assert re.search(r"\b17\b", rules(WebClient().get(link("invite"))))


def test_the_leak_rule_is_said_only_while_it_is_on():
    choose("base.password_leak_check", "false")
    text = rules(WebClient().get(link("invite")))
    assert "leak" not in text.lower() and "shiso" in text.lower(), text


# A link that no longer works


@pytest.mark.parametrize("purpose", ["invite", "setup"])
@pytest.mark.parametrize("why", ["unknown", "used", "expired"])
def test_a_dead_link_is_titled_for_both_reasons(purpose, why):
    address = f"/{purpose}/not-a-real-token"
    if why != "unknown":
        address = link(purpose)
        field = "used_at" if why == "used" else "expires_at"
        AccountToken.objects.update(**{field: timezone.now()})
    response = WebClient().get(address)
    assert response.status_code == 404
    heading = re.search(r"(?s)<h1[^>]*>(.*?)</h1>", response.content.decode())
    assert heading and heading[1].strip() == "This link no longer works"
    assert "has expired" not in shown(response)


# Not found: another person's record, a record that does not exist, a page one may not open


def hidden_records(ui_world: dict[str, Any]) -> dict[str, int]:
    project = Project.objects.get(name="Beta ERP")
    environment = Environment.objects.get(project=project)
    return {"projects": project.pk, "environments": environment.pk, "clients": project.client_id}


@pytest.mark.django_db(transaction=True)
def test_anothers_record_answers_as_a_record_that_does_not_exist(ui_world):
    client = web(consultant(ui_world))
    for route, pk in hidden_records(ui_world).items():
        views = client.get(f"/api/v1/views/{route}").json()
        endpoint = urlsplit(views["resource"]["endpoint"]).path
        theirs = client.get(f"{endpoint}{pk}/")
        missing = client.get(f"{endpoint}999999/")
        assert theirs.status_code in (403, 404), route
        assert (theirs.status_code, theirs.content) == (missing.status_code, missing.content), route
        page = client.get(f"/{route}/{pk}")
        assert page.status_code == client.get(f"/{route}/999999").status_code, route
        assert "Beta" not in page.content.decode(), route


@pytest.mark.django_db(transaction=True)
def test_a_kind_one_may_not_open_answers_the_same_for_any_record(ui_world):
    make_host(name="zz-hidden-server")
    client = web(consultant(ui_world))
    checked = set()
    for declaration in declarations().values():
        route = declaration.route
        if not route or client.get(f"/api/v1/views/{route[1:]}").status_code != 404:
            continue
        record = apps.get_model(declaration.model)._default_manager.first()
        if record is None:
            continue
        checked.add(declaration.model)
        theirs = client.get(f"{declaration.endpoint}{record.pk}/")
        missing = client.get(f"{declaration.endpoint}999999/")
        assert theirs.status_code in (403, 404), declaration.model
        assert (theirs.status_code, theirs.content) == (missing.status_code, missing.content), route
        real = client.get(f"{route}/{record.pk}")
        gone = client.get(f"{route}/999999")
        assert real.status_code == gone.status_code, route
        assert "zz-hidden-server" not in real.content.decode(), route
    assert checked
