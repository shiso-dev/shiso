"""View switcher follow-ups (decision 0172): the loader checks a listed card view exists, and the
saved global list choice survives migration 0032 in both directions."""

import re

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.tests.test_view_switcher import build_only, with_role_view_mode


def test_a_view_mode_listing_card_for_a_model_without_a_card_view_is_refused(tmp_path):
    target, module = with_role_view_mode(tmp_path, "list,card,form")
    views = tmp_path / "accounts/views/accounts_role_views.xml"
    views.write_text(
        re.sub(
            r'  <record id="accounts_role_view_card".*?</record>\n',
            "",
            views.read_text(encoding="utf-8"),
            count=1,
            flags=re.S,
        ),
        encoding="utf-8",
    )
    with pytest.raises(ImproperlyConfigured, match="card"):
        build_only(module)


def migrate_to(target: tuple[str, str]) -> None:
    executor = MigrationExecutor(connection)
    executor.migrate([target])


@pytest.mark.django_db(transaction=True)
def test_migration_0032_keeps_a_saved_global_list_choice_both_ways():
    before = ("accounts", "0031_move_view_logs_external_ids")
    after = ("accounts", "0032_action_views_replace_catalogue_view")
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    migrate_to(before)
    try:
        old = MigrationExecutor(connection).loader.project_state([before]).apps
        user = old.get_model("accounts", "User").objects.create(username="switcher-0032")
        old.get_model("accounts", "InterfacePreference").objects.create(
            user=user, catalogue_view="list"
        )

        migrate_to(after)
        new = MigrationExecutor(connection).loader.project_state([after]).apps
        saved = new.get_model("accounts", "InterfacePreference").objects.get(user_id=user.pk)
        assert saved.action_views == {"/projects": "list", "/hosts": "list"}

        migrate_to(before)  # reversed
        back = MigrationExecutor(connection).loader.project_state([before]).apps
        assert (
            back.get_model("accounts", "InterfacePreference")
            .objects.get(user_id=user.pk)
            .catalogue_view
            == "list"
        )
    finally:
        migrate_to(("accounts", "0032_action_views_replace_catalogue_view"))
    # other modules build on this one: a later test needs their tables as they are now
    assert not MigrationExecutor(connection).migration_plan(leaves)
