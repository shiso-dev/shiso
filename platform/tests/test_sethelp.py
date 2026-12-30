"""A setting explains itself and says which input its kind asks for (DECISIONS 66)."""

from dataclasses import replace
from typing import Any, cast

import pytest

from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.view_engine.checks import validate
from base.view_engine.registry import declarations

pytestmark = pytest.mark.django_db

LIST = "/api/v1/models/configuration.setting"
MODEL = "configuration.Setting"


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


@pytest.fixture
def api():
    return api_as(make_admin("sethelp-admin"))


def row(key: str, kind: str, default: str, **more) -> Setting:
    return Setting.objects.create(
        key=key, label=key, help="What it does.", type=kind, default=default, **more
    )


def test_the_list_carries_every_help_text(api):
    results = api.get(f"{LIST}/").json()["results"]
    stored = dict(Setting.objects.values_list("key", "help"))
    assert results and all(item["help"] == stored[item["key"]] for item in results)


@pytest.mark.parametrize(
    ("kind", "stored", "words", "widget", "more"),
    [
        ("bool", "1", "Yes", {"type": "checkbox", "required": False}, {}),
        ("int", "7", "7", {"type": "text", "inputmode": "numeric"}, {"floor": 0}),
        (
            "choice",
            "a",
            "First",
            {
                "type": "select",
                "choices": [{"value": "a", "label": "First"}, {"value": "b", "label": "Second"}],
            },
            {"choices": [["a", "First"], ["b", "Second"]]},
        ),
        ("time", "02:00", "02:00", {"type": "time"}, {}),
        ("text", "x", "x", {}, {}),
    ],
)
def test_every_kind_reads_in_words_and_names_its_input(api, kind, stored, words, widget, more):
    setting = row(f"base.sethelp_{kind}", kind, stored, **more)
    body = api.get(f"{LIST}/{setting.pk}").json()
    assert (body["value"], body["default"]) == (stored, stored)  # the API's values are unchanged
    assert (body["current"], body["default_text"]) == (words, words)
    assert body["value_input"] == widget


def test_the_api_still_takes_the_stored_form(api):
    setting = row("base.sethelp_bool", "bool", "false")
    answer = api.patch(f"{LIST}/{setting.pk}", {"value": "true"}, format="json")
    assert answer.status_code == 200 and answer.json()["value"] == "true"
    refused = api.patch(f"{LIST}/{setting.pk}", {"value": "yes"}, format="json")
    assert refused.status_code == 400


@pytest.mark.parametrize(
    ("part", "attribute", "message"),
    [
        ("list", "help_field", "Unknown help field: nope"),
        ("form", "help_field", "Unknown help field: nope"),
        ("form", "input_field", "Unknown input field: nope"),
        ("title", "help_field", "Unknown help field: nope"),
    ],
)
def test_a_view_that_names_an_unknown_field_fails(part, attribute, message):
    models = declarations()
    model = models[MODEL]
    wrong: dict[str, Any] = {attribute: "nope"}
    listed, form = cast(Any, model.list), cast(Any, model.form)
    if part == "title":
        broken = replace(model, form=replace(form, **wrong))
    elif part == "list":
        first, *rest = listed.children
        broken = replace(model, list=replace(listed, children=(replace(first, **wrong), *rest)))
    else:
        header, group, *rest = form.children
        first, *others = group.children
        group = replace(group, children=(replace(first, **wrong), *others))
        broken = replace(model, form=replace(form, children=(header, group, *rest)))
    errors = validate(broken, {**models, MODEL: broken})
    assert any(message in error for error in errors), errors


def test_every_yes_or_no_setting_says_what_on_does():
    helps = list(Setting.objects.filter(type="bool").values_list("help", flat=True))
    assert len(helps) >= 3 and all(text.startswith("On: ") for text in helps), helps


def test_no_help_starts_in_the_middle_of_a_thought():
    assert not Setting.objects.filter(help__startswith="Also").exists()
    kept = Setting.objects.get(key="base.token_retention_days").help
    assert kept.startswith("How long a token that no longer works stays listed")


def test_the_enrolment_link_has_one_name():
    setting = Setting.objects.get(key="fleet.enrollment_link_minutes")
    assert "link" in setting.label and "link" in setting.help
    assert "token" not in setting.help
