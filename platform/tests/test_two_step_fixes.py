"""TS2 part 3: what a fresh user found in two-step sign-in (server side)."""

import time
from urllib.parse import urlencode

import pytest
from allauth.account.internal.flows.login import AUTHENTICATION_METHODS_SESSION_KEY
from django.contrib.sessions.models import Session
from django.test import Client as WebClient

from base.accounts import services
from base.tests.invitations_grants_helpers import require_mfa_for
from base.tests.m02_world import ensure_roles
from base.tests.mfa_flow_helpers import ACTIVATE, login, make_user
from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.outbox_helpers import committed
from base.tests.setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = pytest.mark.django_db
CODES = "/accounts/2fa/recovery-codes/"
DEACTIVATE = "/accounts/2fa/totp/deactivate/"
REAUTHENTICATE = "/accounts/reauthenticate/"
ROLES_HINT = "Type everyone, or role codes such as administrator, developer"
# Never followed: another site, however it is spelt, and a script.
HOSTILE = [
    "https://evil.example/x",
    "//evil.example/x",
    "\\\\evil.example/x",
    "javascript:alert(1)",
]


@pytest.fixture(autouse=True)
def roles():
    ensure_roles()


def newcomer() -> WebClient:
    return login(make_user("p", "developer"))


def set_up(client: WebClient):
    client.get(ACTIVATE)
    with clock():
        return client.post(ACTIVATE, {"code": code_at(client.session["mfa.totp.secret"])})


def open_shiso_link(client: WebClient, address: str) -> str:
    page = client.get(address).content.decode()
    return page.split('<a class="btn" href="', 1)[1].split('"', 1)[0]


# rule 2


@pytest.mark.parametrize("method", ["get", "post"])
def test_a_request_of_nobody_signed_in_says_so(method):
    address = {"get": "/api/v1/session/trusted-browsers", "post": "/api/v1/session/activity"}
    response = getattr(WebClient(), method)(address[method])
    assert response.status_code == 403
    assert response.json()["code"] == "not_signed_in"


def test_a_refused_page_of_somebody_signed_in_does_not_say_so():
    require_mfa_for("administrator")
    response = newcomer().get("/api/v1/session-limits")
    assert response.json().get("code") != "not_signed_in"


# rule 3


def test_the_set_up_address_of_somebody_who_has_the_app_leads_to_shiso():
    client = newcomer()
    set_up(client)
    response = client.get(ACTIVATE)
    assert (response.status_code, response["Location"]) == (302, "/")


@pytest.mark.parametrize(
    ("setting", "role", "reason"),
    [
        ("everyone", None, "SHISO asks everyone for two-step sign-in"),
        ("administrator", "administrator", "Your role requires it"),
    ],
)
def test_the_turn_off_page_gives_the_right_reason_and_a_way_back(setting, role, reason):
    require_mfa_for(*setting.split(","))
    user = make_user("boss", "administrator" if role else "developer")
    add_totp(user)
    client = WebClient()
    client.force_login(user)
    client.post(REAUTHENTICATE, {"password": PASSWORD})
    page = client.get(DEACTIVATE, HTTP_REFERER="http://testserver/projects/1").content.decode()
    assert reason in page
    assert 'href="http://testserver/projects/1"' in page
    for hostile in HOSTILE:
        page = client.get(DEACTIVATE, HTTP_REFERER=hostile).content.decode()
        assert "evil" not in page and "javascript:" not in page


# rule 4


@pytest.mark.parametrize("how", ["first load", "click in an open page"])
def test_the_page_the_person_wanted_opens_after_set_up(how):
    client = newcomer()
    if how == "first load":
        assert client.get("/projects/1")["Location"] == ACTIVATE
    else:
        client.get(f"{ACTIVATE}?{urlencode({'next': '/projects/1'})}")
    codes = set_up(client)["Location"]
    assert open_shiso_link(client, codes) == "/projects/1"
    assert client.get(ACTIVATE)["Location"] == "/projects/1"  # Back from the codes


@pytest.mark.parametrize("hostile", HOSTILE)
def test_only_an_address_of_shiso_is_followed(hostile):
    client = newcomer()
    client.get("/projects/1")
    client.get(f"{ACTIVATE}?{urlencode({'next': hostile})}")
    codes = set_up(client)["Location"]
    assert open_shiso_link(client, codes) == "/projects/1"  # the hostile one replaced nothing
    assert open_shiso_link(client, f"{CODES}?{urlencode({'next': hostile})}") == "/"
    assert client.get(f"{ACTIVATE}?{urlencode({'next': hostile})}")["Location"] == "/projects/1"


@pytest.mark.parametrize("hostile", HOSTILE)
def test_a_path_that_looks_like_another_site_is_not_followed(hostile):
    client = newcomer()
    session = client.session
    session["two_step_wanted"] = hostile
    session.save()
    assert open_shiso_link(client, set_up(client)["Location"]) == "/"


# rule 5


def test_the_password_is_not_asked_again_directly_after_sign_in():
    client = newcomer()
    assert client.get(ACTIVATE).status_code == 200


def test_the_password_is_asked_when_the_sign_in_is_not_fresh():
    client = newcomer()
    session = client.session
    methods = session[AUTHENTICATION_METHODS_SESSION_KEY]
    methods[-1]["at"] = time.time() - 301
    session[AUTHENTICATION_METHODS_SESSION_KEY] = methods
    session.save()
    assert client.get(ACTIVATE)["Location"].startswith(REAUTHENTICATE)


def test_making_recovery_codes_later_still_asks():
    client = newcomer()
    set_up(client)
    session = client.session
    methods = session[AUTHENTICATION_METHODS_SESSION_KEY]
    for method in methods:
        method["at"] -= 301
    session[AUTHENTICATION_METHODS_SESSION_KEY] = methods
    session.save()
    for address in (CODES, CODES + "generate/"):
        assert client.get(address)["Location"].startswith(REAUTHENTICATE)


# rule 6


def test_the_set_up_page_says_what_an_authenticator_app_is():
    page = newcomer().get(ACTIVATE, follow=True).content.decode()
    assert "An authenticator app is" in page
    assert "when you sign in" in page


@pytest.mark.parametrize("value", ["", "tester", "developer", "administrator,tester"])
def test_both_messages_of_the_setting_say_what_to_type(value):
    with pytest.raises(ValueError) as refused:
        services.check_mfa_required_roles(value)
    assert str(refused.value).endswith(ROLES_HINT)


# rule 7


@committed  # allauth's messages are added on commit, inside the request
def test_the_first_recovery_codes_show_only_download_and_open_shiso():
    client = newcomer()
    codes = set_up(client)["Location"]
    page = client.get(codes).content.decode()
    assert page.index("Authenticator app activated") < page.index("Save your recovery codes")
    assert page.count("Authenticator app activated") == 1
    assert "Download codes" in page and "Open SHISO" in page
    assert "Generate new codes" not in page and 'href="/preferences' not in page
    later = client.get(CODES).content.decode()
    assert "Generate new codes" in later and 'href="/preferences#tab=security"' in later


# rule 8


def test_a_wrong_code_leaves_no_answered_post_behind():
    client = newcomer()
    client.get(ACTIVATE)
    secret = client.session["mfa.totp.secret"]
    with clock():
        response = client.post(
            ACTIVATE, {"code": "000000" if code_at(secret) != "000000" else "111111"}
        )
    assert (response.status_code, response["Location"]) == (302, ACTIVATE)
    page = client.get(ACTIVATE).content.decode()
    assert "Incorrect code." in page
    assert client.session["mfa.totp.secret"] == secret  # the scanned QR code still works
    assert "Incorrect code." not in client.get(ACTIVATE).content.decode()


def aged(client: WebClient) -> None:
    session = client.session
    methods = session[AUTHENTICATION_METHODS_SESSION_KEY]
    for method in methods:
        method["at"] -= 301
    session[AUTHENTICATION_METHODS_SESSION_KEY] = methods
    session.save()


def test_back_from_the_refusal_is_not_the_password_page():
    client = newcomer()
    set_up(client)
    aged(client)
    asked = client.get(DEACTIVATE, HTTP_REFERER="http://testserver/preferences")["Location"]
    assert asked.startswith(REAUTHENTICATE)
    client.post(asked, {"password": PASSWORD})
    page = client.get(DEACTIVATE, HTTP_REFERER=f"http://testserver{asked}").content.decode()
    assert 'href="http://testserver/preferences">Back</a>' in page
    page = client.get(DEACTIVATE).content.decode()  # the address typed
    assert 'href="/">Open SHISO</a>' in page


def test_the_set_up_address_as_its_own_next_does_not_loop():
    client = newcomer()
    set_up(client)
    first = client.get(f"{ACTIVATE}?{urlencode({'next': ACTIVATE})}")["Location"]
    assert client.get(first)["Location"] == "/"


def test_files_a_browser_asks_for_do_not_replace_the_wanted_page():
    client = newcomer()
    client.get("/projects/1")
    for path in ("ico", "svg"):
        client.get(f"/favicon.{path}")
    for path in ("/apple-touch-icon.png", "/site.webmanifest", "/shiso-wordmark.svg"):
        client.get(path)
    assert client.session["two_step_wanted"] == "/projects/1"


# A browser drops tabs and line breaks from a link, so these become "//evil..." there, and Django's
# check of an address lets them through.
BROKEN = ["/\t//evil.example/x", "/\n//evil.example/x", "/\t\\/evil.example"]


def assert_stays_here(address: str) -> None:
    assert address.startswith("/") and address[1:2] not in ("/", "\\"), repr(address)
    assert not any(char <= " " for char in address), repr(address)


@pytest.mark.parametrize("broken", BROKEN)
def test_a_broken_address_never_leads_to_another_site(broken):
    client = newcomer()
    client.get(f"{ACTIVATE}?{urlencode({'next': broken})}")
    codes = set_up(client)["Location"]
    assert_stays_here(open_shiso_link(client, codes))
    assert_stays_here(open_shiso_link(client, f"{CODES}?{urlencode({'next': broken})}"))
    assert_stays_here(client.get(f"{ACTIVATE}?{urlencode({'next': broken})}")["Location"])
    page = client.get(DEACTIVATE, HTTP_REFERER=broken).content.decode()
    back = page.split('<a class="btn btn-secondary" href="', 1)[1].split('"', 1)[0]
    assert_stays_here(back)


def test_a_request_of_nobody_signed_in_leaves_no_session():
    before = Session.objects.count()
    WebClient().get(DEACTIVATE, HTTP_REFERER="http://testserver/projects/1")
    assert Session.objects.count() == before
