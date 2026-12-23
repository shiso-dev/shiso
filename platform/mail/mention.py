"""Mentions in a text: stored by the person's ID, shown with the name they have now.

A stored mention is `@`, the ID between two `MARK`s; `mark` writes it for people the message may
mention, and `TextField` takes `MARK` out of what people send, so nobody can ask for a name by
typing an ID. Whatever shows a stored text (a page, later an email) goes through `named`."""

import re
from collections.abc import Iterable
from typing import Any

from rest_framework import serializers

from base.accounts.models import User
from mail.access import person_name

MARK = "\ue000"  # a private-use character: no keyboard types it and no font shows it
STORED = re.compile(f"@{MARK}(\\d+){MARK}")
MAX_LENGTH = 65_536


class TextField(serializers.CharField):
    """The text of a message as a person sends it."""

    def __init__(self, **kwargs: Any) -> None:
        words: Any = {"max_length": f"A text may be at most {MAX_LENGTH:,} characters long."}
        super().__init__(allow_blank=True, max_length=MAX_LENGTH, error_messages=words, **kwargs)

    def run_validation(self, data: Any = serializers.empty) -> Any:
        if isinstance(data, str):  # a browser sends a line break in a form as two characters
            data = data.replace("\r\n", "\n").replace(MARK, "")
        return super().run_validation(data)


def mark(text: str, people: Iterable[User]) -> str:
    """`text` with each `@Name` of `people` as their ID. The longest name wins, and people of one
    name are taken in order."""
    ids: dict[str, list[int]] = {}
    for person in people:
        ids.setdefault(person_name(person), []).append(person.pk)
    if not ids:
        return text

    def stored(found: re.Match[str]) -> str:
        same = ids[found[1]]
        return f"@{MARK}{same.pop(0) if len(same) > 1 else same[0]}{MARK}"

    names = "|".join(re.escape(name) for name in sorted(ids, key=len, reverse=True))
    return re.sub(rf"@({names})(?!\w)", stored, text)


def people_in(texts: Iterable[str]) -> list[User]:
    """Who stored texts mention, in the order of the text, once for each mention."""
    ids = [int(found[1]) for text in texts for found in STORED.finditer(text)]
    people = User.objects.in_bulk(ids) if ids else {}
    return [people[pk] for pk in ids if pk in people]


def named(text: str, names: dict[int, str]) -> str:
    """A stored text with the names of `names` (`{ID: name}`)."""
    return STORED.sub(lambda found: "@" + names.get(int(found[1]), "a deleted person"), text)
