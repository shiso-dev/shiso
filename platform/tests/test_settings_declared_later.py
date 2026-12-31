"""What can happen to a setting with levels after it was declared, and keys that cannot be."""

# ruff: noqa: F811  (fixtures imported from the tests of own values)

from typing import Any

import pytest

from base.configuration import values
from base.configuration.models import Setting
from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import api_as
from fleet.tests.agents_helpers import make_host
from tests.test_settings_levels_declared import declaration
from tests.test_settings_own_values import (  # noqa: F401  (fixtures)
    FIELD,
    KEY,
    SECTION,
    _fresh_cache,
    address,
    admin,
    declare,
    make_env,
    save,
    shown,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def broken_lookup(monkeypatch):
    def server_of(environment: Any) -> Any:
        raise RuntimeError("the lookup of a module is broken")

    lookups = classmethod(lambda cls: {KEY: server_of})
    monkeypatch.setattr(Environment, "setting_servers", lookups, raising=False)


@pytest.mark.parametrize("own", [None, "7"])
def test_a_lookup_that_fails_leaves_the_page_and_marks_what_is_inherited_unknown(
    declare, admin, broken_lookup, caplog, own
):
    declare()
    env = make_env()
    assert save(admin, env.client, **{FIELD: "1"}).status_code == 200
    # a server has a value, so the engine must ask which server is meant
    assert save(admin, make_host(), **{FIELD: "2"}).status_code == 200
    if own:
        assert save(admin, env, **{FIELD: own}).status_code == 200
    given = shown(admin, env)
    assert given[FIELD] == own
    assert given["inherited_settings"][FIELD] == {"value": None, "source": None}
    assert KEY in caplog.text
    assert api_as(admin).patch(address(env), {"name": "new name"}, format="json").status_code == 200
    with pytest.raises(RuntimeError):  # what a job would use is never guessed
        values.explain(KEY, env)
    if not own:
        with pytest.raises(RuntimeError):
            values.settings_value(KEY, env)


def test_a_level_that_a_release_drops_is_not_listed_any_more(declare, admin):
    setting = declare()
    env = make_env()
    assert save(admin, env, **{FIELD: "5"}).status_code == 200
    assert save(admin, env.client, **{FIELD: "6"}).status_code == 200
    setting.levels = ["client"]
    setting.save(update_fields=["levels"])
    listed = api_as(admin).get(SECTION).json()["different_for"]
    assert [row["level"] for row in listed] == ["client"]


@pytest.mark.parametrize(
    "key",
    [
        "name",  # the field of a record
        "inherited_settings",
        "sample.a__b",  # the field of "sample.a.b"
        "sample.a_.b",
        "sample._a",
        "sample.keep.production",  # the field of "sample.keep" for production
        "Sample.keep",
    ],
)
def test_a_key_whose_field_could_be_taken_is_refused(key):
    problem = Setting.declaration_error(declaration(key=key, levels=["client"]))
    assert key in (problem or "")


def test_an_ordinary_key_passes():
    for key in ("sample.keep_days", "sample.part.keep2"):
        assert Setting.declaration_error(declaration(key=key, levels=["client"])) is None
