"""U6c2: one label map and one grouping for the 20 permissions; the role form and the person form
are declared from them; the roles list stays short."""

import re
from collections.abc import Iterator
from typing import Any

import pytest

from base.accounts import level_sets, person_permissions
from base.view_engine.declarations import Field, Group, Input
from base.view_engine.registry import declarations

ROLES = declarations()["accounts.Role"]
PEOPLE = declarations()["accounts.User"]


def walk(node: Any) -> Iterator[Any]:
    yield node
    for child in getattr(node, "children", ()):
        yield from walk(child)


def test_every_permission_has_one_sentence_case_label_in_one_group():
    grouped = [c for caps in level_sets.GROUPS.values() for c in caps]
    assert sorted(grouped) == sorted(level_sets.LEVELS)
    assert len(grouped) == len(level_sets.LEVELS) == 21
    labels = level_sets.CAPABILITY_LABELS
    assert len(set(labels.values())) == 21
    for label in labels.values():
        assert label[0].isupper() and not re.search(r"\s[A-Z]", label), label
        assert "_" not in label


def test_the_group_names_repeat_no_word():
    for name in level_sets.GROUPS:
        words = name.lower().split()
        assert len(words) == len(set(words)), name


def test_the_role_form_declares_the_shown_permissions_grouped_from_the_map():
    # Only permissions a feature reads are shown (decision 0148); grouping still comes from the map.
    form = ROLES.form
    groups = [n for n in form.children if isinstance(n, Group) and n.label]
    assert [g.label for g in groups] == list(level_sets.SHOWN_GROUPS)
    for group in groups:
        inputs = [n for n in group.children if isinstance(n, Input)]
        assert [(i.field, i.label) for i in inputs] == [
            (c, level_sets.CAPABILITY_LABELS[c]) for c in level_sets.SHOWN_GROUPS[group.label]
        ]


def test_the_roles_list_shows_the_name_and_every_permission():
    columns = {n.key for n in walk(ROLES.list) if isinstance(n, Field)}
    shown = {f"{c}_label" for group in level_sets.SHOWN_GROUPS.values() for c in group}
    assert columns == {"name"} | shown


def test_the_person_form_has_a_permissions_section():
    fields = [n for n in walk(PEOPLE.form) if isinstance(n, Field) and n.field == "permissions"]
    assert [(f.widget, f.block) for f in fields] == [("access", True)]


@pytest.mark.django_db
def test_the_person_permissions_use_the_label_map():
    from base.accounts.models import User

    user = User.objects.create_user("p", "p@example.com", "x")
    rows = person_permissions.permissions_of(user)
    assert [r["label"] for r in rows] == [
        level_sets.CAPABILITY_LABELS[c] for c in person_permissions.capabilities()
    ]
    assert all(r["group"] in level_sets.GROUPS for r in rows)


@pytest.mark.django_db
def test_an_expired_access_line_is_not_shown_in_the_permissions(settings):
    from datetime import timedelta

    from django.utils import timezone

    from base.accounts.models import Grant, Role, User

    user = User.objects.create_user("q", "q@example.com", "x")
    role = Role.objects.get(key="developer")
    Grant.objects.create(user=user, role=role, expires_at=timezone.now() + timedelta(days=1))
    Grant.objects.create(user=user, role=role, expires_at=timezone.now() - timedelta(days=1))
    [row, *_] = person_permissions.permissions_of(user)
    assert len(row["lines"]) == 1
