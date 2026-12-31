"""Settings, Projects: Backups, Code and Deployments have a page that shows and saves all values of the subject.
The two sign-out times are changed on Security only. Administrators only, everywhere."""

from typing import Any

import pytest
from django.test import Client as WebClient
from rest_framework.test import APIClient

from base.accounts import services as accounts
from base.accounts.models import Grant, Role, User
from base.configuration import services
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tenancy.models import Client, Project
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.view_engine import data_files

pytestmark = pytest.mark.django_db

CODE, BACKUPS = "/api/v1/settings/code", "/api/v1/settings/backups"
SECURITY = "/api/v1/settings/security"
BRANCHES, FIELD = "source.most_branches", "source__most_branches"
IDLE, MAX = "base.session_idle_minutes", "base.session_max_hours"
IDLE_FIELD, MAX_FIELD = "base__session_idle_minutes", "base__session_max_hours"
PAGES = [
    ("backups", "/settings/backups"),
    ("code", "/settings/code"),
    ("deploy", "/settings/deployments"),
]
MENUS = {
    "backup.backup_menu_backups",
    "source.source_menu_code",
    "deploy.deploy_menu_deployments",
}


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


@pytest.fixture
def admin() -> User:
    return make_admin("pages-admin")


def person(role: str, name: str = "") -> User:
    user = make_user(name or f"pages-{role}")
    client = Client.objects.create(name=f"C {user.username}", slug=user.username.replace("_", "-"))
    Project.objects.create(client=client, name="P")
    Grant.objects.create(user=user, role=Role.objects.get(key=role), client=client)
    return user


def settings_items(api: Any) -> list[dict[str, Any]]:
    tree = api.get("/api/v1/navigation?version=2").json()
    return [
        item for app in tree["apps"] if app["key"] == "base.menu_settings" for item in app["items"]
    ]


def client_action(api: Any, route: str) -> Any:
    return api.get("/api/v1/client-actions/settings_section", {"route": route})


def browser(user: User) -> WebClient:
    web = WebClient()
    web.force_login(user)
    return web


# The menu and the page ---------------------------------------------------------------------------


def test_the_list_of_settings_has_a_page_for_each_subject_under_the_heading_projects(admin):
    items = settings_items(api_as(admin))
    projects = [i for i in items if i.get("section", {}).get("label") == "Projects"]
    assert [(i["label"], i["route"], i.get("icon")) for i in projects] == [
        ("Backups", "/settings/backups", "database"),
        ("Code", "/settings/code", "code-xml"),
        ("Deployments", "/settings/deployments", "layers"),
    ]
    assert [i["action"] for i in projects] == [
        {"type": "client", "tag": "settings_section", "parameters": {"section": section}}
        for section, _ in PAGES
    ]


@pytest.mark.parametrize(("section", "route"), PAGES)
def test_an_administrator_opens_the_page_of_a_subject(admin, section, route):
    answer = client_action(api_as(admin), route)
    assert answer.status_code == 200
    assert answer.json() == {
        "type": "client",
        "tag": "settings_section",
        "parameters": {"section": section},
    }


def test_the_security_page_says_that_it_is_the_page_of_its_subject(admin):
    answer = api_as(admin).get("/api/v1/client-actions/security", {"route": "/security"})
    assert answer.json()["parameters"] == {"section": "security"}


@pytest.mark.parametrize("role", ["developer", "functional_consultant", "operations"])
def test_nobody_else_gets_the_menu_entry_or_the_page(admin, role):
    assert MENUS <= {i["key"] for i in settings_items(api_as(admin))}  # the control
    user = person(role)
    assert not MENUS & {i["key"] for i in settings_items(api_as(user))}
    for _, route in PAGES:
        assert client_action(api_as(admin), route).status_code == 200  # the control
        assert client_action(api_as(user), route).status_code == 404


@pytest.mark.parametrize(("section", "route"), PAGES)
def test_the_address_of_a_page_opens_for_administrators_only(admin, section, route):
    """Needs the built web client, as every address of the app does."""
    assert browser(admin).get(route).status_code == 200
    for role in ("developer", "functional_consultant", "operations"):
        assert browser(person(role)).get(route).status_code == 404


# Who may read and save (holds what the address already does) -------------------------------------


def assert_refused(api: Any) -> None:
    for address, name in ((CODE, FIELD), (BACKUPS, "backup__upload_limit")):
        assert api.get(address).status_code == 404
        assert api.patch(address, {name: "11"}, format="json").status_code == 404
    assert Setting.objects.get(key=BRANCHES).value is None
    assert Setting.objects.get(key="backup.upload_limit").value is None


@pytest.mark.parametrize("role", ["developer", "functional_consultant", "operations"])
def test_nobody_else_reads_or_saves_the_values_of_a_subject(admin, role):
    assert api_as(admin).get(CODE).status_code == 200  # the control
    assert_refused(api_as(person(role)))


def test_the_token_of_a_service_account_reads_and_saves_nothing(admin):
    account = User.objects.create(
        username="pages-robot", is_service_account=True, service_account_owner=admin
    )
    client = Client.objects.create(name="Robot", slug="robot")
    Grant.objects.create(user=account, role=Role.objects.get(key="developer"), client=client)
    _, raw = accounts.issue_api_token(admin, account)
    assert_refused(APIClient(HTTP_AUTHORIZATION=f"Bearer {raw}"))


def test_who_loses_the_role_between_opening_and_saving_is_refused(admin):
    api = api_as(admin)
    assert api.get(CODE).status_code == 200
    Grant.objects.filter(user=admin).delete()
    assert api.patch(CODE, {FIELD: "11"}, format="json").status_code == 404
    assert Setting.objects.get(key=BRANCHES).value is None


@pytest.mark.parametrize(
    "foreign",
    ["backup__upload_limit", "base__list_page_size", "base__session_idle_minutes"],
    ids=["another subject", "configuration", "security"],
)
def test_a_save_that_names_a_setting_of_another_place_stores_nothing(admin, foreign):
    answer = api_as(admin).patch(CODE, {FIELD: "11", foreign: "11"}, format="json")
    assert answer.status_code == 400 and foreign in answer.json()
    assert Setting.objects.get(key=BRANCHES).value is None
    assert Setting.objects.get(key=foreign.replace("__", ".")).value is None


# What the page is drawn from ---------------------------------------------------------------------


def form(admin: User, address: str) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = api_as(admin).get(address).json()["form"]
    return groups


def field(admin: User, address: str, name: str) -> dict[str, Any]:
    return next(f for group in form(admin, address) for f in group["fields"] if f["name"] == name)


def test_the_fields_come_in_the_order_of_their_numbers_then_keys(admin):
    Setting.objects.filter(key="source.new_repositories_per_day").update(sequence=10)
    group, _ = form(admin, CODE)
    assert group["heading"] == "Repositories"
    rows = Setting.objects.filter(section="code", heading="Repositories")
    named = [r.key.replace(".", "__") for r in rows.order_by("sequence", "key")]
    assert [f["name"] for f in group["fields"]] == named
    assert [f["name"] for f in group["fields"]][:3] == [
        "source__largest_repository_gb",
        "source__new_repositories_per_day",
        "source__most_branches",
    ]


def test_the_headings_come_in_order_with_their_fields(admin):
    def shown() -> list[tuple[str, list[str]]]:
        return [(g["heading"], [f["name"] for f in g["fields"]]) for g in form(admin, BACKUPS)]

    notice = ("Subscription", ["backup__enterprise_notice_days"])
    assert shown()[-1] == notice
    assert [heading for heading, _ in shown()][0] == "Storage"
    Setting.objects.filter(key="backup.enterprise_notice_days").update(sequence=1)
    assert shown()[0][0] == "Subscription"
    named = {name for _, names in shown() for name in names}
    rows = Setting.objects.filter(section="backups")
    assert named == {row.key.replace(".", "__") for row in rows}


def test_a_field_brings_its_words_input_default_and_suggestion(admin):
    Setting.objects.filter(key=BRANCHES).update(label="Branches at most", help="From the data.")
    Setting.objects.filter(key=BRANCHES).update(value="20")
    row = Setting.objects.get(key=BRANCHES)
    shown = field(admin, CODE, FIELD)
    assert shown["label"] == "Branches at most" and shown["help"] == "From the data."
    assert shown["value_input"] == {"type": "text", "inputmode": "numeric"}
    assert (shown["default"], shown["default_text"]) == ("1000", "1000")
    assert (shown["minimum"], shown["maximum"]) == (10, 10000)
    # the sentence is there while the stored value is inside: the page shows it while one types
    assert row.warning == "" and shown["warning"] == row.warning_text
    assert shown["warning_level"] == "range" and shown["other_warning"] == ""


def test_a_security_setting_warns_more_strongly_on_its_page(admin):
    shown = field(admin, SECURITY, IDLE_FIELD)
    assert shown["warning_level"] == "security"
    assert shown["warning"] == Setting.objects.get(key=IDLE).warning_text


def test_what_another_setting_or_module_says_stands_beside_the_range(admin, monkeypatch):
    monkeypatch.setitem(services.WARNINGS, BRANCHES, lambda: "The other one counts.")
    assert field(admin, CODE, FIELD)["other_warning"] == "The other one counts."


@pytest.mark.parametrize(
    ("columns", "value_input", "words"),
    [
        ({"type": "bool", "default": "true"}, {"type": "checkbox", "required": False}, "Yes"),
        (
            {"type": "choice", "default": "d", "choices": [["d", "Every day"], ["w", "Weekly"]]},
            {
                "type": "select",
                "choices": [
                    {"value": "d", "label": "Every day"},
                    {"value": "w", "label": "Weekly"},
                ],
            },
            "Every day",
        ),
        ({"type": "time", "default": "02:00"}, {"type": "time"}, "02:00"),
        ({"type": "text", "default": "abc"}, {}, "abc"),
    ],
    ids=["yes or no", "choice", "time", "text"],
)
def test_each_kind_of_value_names_its_input_and_says_its_default(
    admin, columns, value_input, words
):
    Setting.objects.filter(key=BRANCHES).update(minimum=None, maximum=None, **columns)
    shown = field(admin, CODE, FIELD)
    assert (shown["value_input"], shown["default_text"]) == (value_input, words)
    assert (shown["warning"], shown["warning_level"]) == ("", "")


# The sign-out times ------------------------------------------------------------------------------


def test_the_sign_out_times_are_not_on_configuration(admin):
    listed = api_as(admin).get("/api/v1/models/configuration.setting/", {"search": "session"})
    assert not {IDLE, MAX} & {row["key"] for row in listed.json()["results"]}
    for key in (IDLE, MAX):
        url = f"/api/v1/models/configuration.setting/{Setting.objects.get(key=key).pk}"
        assert api_as(admin).get(url).status_code == 404


def test_the_sign_out_times_are_saved_and_emptied_with_the_security_settings(admin):
    api = api_as(admin)
    saved = api.patch(SECURITY, {IDLE_FIELD: "500", MAX_FIELD: "30"}, format="json")
    assert saved.status_code == 200, saved.content
    assert (settings_value(IDLE), settings_value(MAX)) == (500, 30)
    for empty in ("", None):
        api.patch(SECURITY, {IDLE_FIELD: "10"}, format="json")
        assert api.patch(SECURITY, {IDLE_FIELD: empty}, format="json").status_code == 200
        assert settings_value(IDLE) == 60


@pytest.mark.parametrize("raw", ["0", "-5", "soon"])
def test_an_impossible_sign_out_time_is_refused(admin, raw):
    answer = api_as(admin).patch(SECURITY, {IDLE_FIELD: raw, MAX_FIELD: "8"}, format="json")
    assert answer.status_code == 400 and IDLE_FIELD in answer.json()
    assert (settings_value(IDLE), settings_value(MAX)) == (60, 12)


def test_a_sign_out_time_chosen_before_the_upgrade_stays(admin):
    Setting.objects.filter(key__in=[IDLE, MAX]).update(section="")
    Setting.objects.filter(key=IDLE).update(value="30")
    Setting.objects.filter(key=MAX).update(value="8")
    data_files.load_data()
    forget()
    for key, value in ((IDLE, "30"), (MAX, "8")):
        row = Setting.objects.get(key=key)
        assert (row.section, row.value) == ("security", value)


# Search ------------------------------------------------------------------------------------------


def found(user: User, label: str) -> list[str]:
    results = api_as(user).get("/api/v1/search", {"q": label}).json()["results"]
    return [h["route"] for h in results if h["kind"] == "setting" and h["label"] == label]


@pytest.mark.parametrize(
    ("key", "route"),
    [
        (BRANCHES, "/settings/code#field=source__most_branches"),
        (
            "backup.enterprise_notice_days",
            "/settings/backups#field=backup__enterprise_notice_days",
        ),
        (IDLE, "/security"),
    ],
)
def test_search_leads_to_the_page_on_which_the_setting_stands(admin, key, route):
    assert found(admin, Setting.objects.get(key=key).label) == [route]


def test_search_still_opens_a_setting_of_configuration_by_itself(admin):
    row = Setting.objects.get(key="base.list_page_size")
    assert found(admin, row.label) == [f"/configuration/{row.pk}"]


def test_search_offers_a_setting_of_a_subject_to_administrators_only(admin):
    label = Setting.objects.get(key=BRANCHES).label
    assert found(admin, label)  # the control
    assert found(person("developer"), label) == []


# Words -------------------------------------------------------------------------------------------


def test_a_refusal_writes_its_numbers_with_the_thousands_sign(admin):
    row = Setting(type="int", floor=1000, ceiling=14400)
    with pytest.raises(ValueError, match="at least 1,000$"):
        row.parse("999")
    with pytest.raises(ValueError, match="at most 14,400$"):
        row.parse("14401")
    answer = api_as(admin).patch(CODE, {FIELD: "1000001"}, format="json")
    assert answer.json() == {FIELD: ["The value must be at most 1,000,000."]}
