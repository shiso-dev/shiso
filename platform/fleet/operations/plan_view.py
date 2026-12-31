"""What a person reads of a stored plan: the lines of the tab Plan, and the environments a plan or
a result reaches. Who may not see an environment reads a count of it, never its name or number.
Judged for each reader when read; the stored plan keeps the numbers."""

import logging
from collections.abc import Iterator
from typing import Any

from django.db import transaction

from base.accounts.authority import AuthorityContext, visible_environments
from base.accounts.models import User
from base.audit.redaction import scrub_document
from fleet.operations.actions import ACTIONS, Action, reach
from fleet.operations.models import Operation
from fleet.service_control import planning

logger = logging.getLogger(__name__)

# the names of `server_change` effects, in usual words
CHANGES = {"release_link": "Release in use", "addons_path": "Add-ons path"}
ALSO = "Also affects {}"
UNPLACED = (
    "a service or database that is not linked to an environment. "
    "Only an administrator can approve this."
)
# whoever approves must not take the general rows for the whole plan
INCOMPLETE = {
    "what": "SHISO cannot show all details of this plan. "
    "Look at Technical details before you approve.",
    "file": "",
    "before": "",
    "after": "",
    "what_look": {"tone": "warning", "icon": "warning"},
}


def counted(document: Any, ctx: AuthorityContext) -> Any:
    """`document` with every list of `shared` environments that the reader may not see whole
    replaced by its length. An agent's answer may hold anything under that key: the numbers are
    looked up once, and a list with anything else in it is only counted."""
    numbers = {n for found in _shared_lists(document) for n in found if _is_number(n)}
    seen: set[int] = set()
    if numbers:
        found = visible_environments(ctx).filter(pk__in=numbers)
        seen = set(found.values_list("pk", flat=True))
    return _hide(document, seen)


def _is_number(value: Any) -> bool:
    return type(value) is int and 0 < value < 2**63  # not True, and nothing the database refuses


def _shared_lists(document: Any) -> Iterator[list[Any]]:
    if isinstance(document, list):
        for item in document:
            yield from _shared_lists(item)
    elif isinstance(document, dict):
        for key, value in document.items():
            if key == "shared" and isinstance(value, list):
                yield value
            yield from _shared_lists(value)


def _hide(document: Any, seen: set[int]) -> Any:
    if isinstance(document, list):
        return [_hide(item, seen) for item in document]
    if not isinstance(document, dict):
        return document
    return {
        key: len(value)
        if key == "shared"
        and isinstance(value, list)
        and not all(_is_number(n) and n in seen for n in value)
        else _hide(value, seen)
        for key, value in document.items()
    }


def rows(operation: Operation, effects: list[dict[str, Any]], viewer: User) -> list[dict[str, Any]]:
    """The action's own rows, or the general shape, then whom the plan reaches beyond them."""
    action = ACTIONS.get(operation.action_type)  # None: its module is not loaded any more
    # an action gets no number that the reader may not see, so its rows cannot show one
    read = counted(scrub_document(effects), AuthorityContext.for_user(viewer))
    return _own_or_general(operation.action_type, action, read, viewer) + _reached(effects, viewer)


def _own_or_general(
    action_type: str, action: Action | None, read: list[dict[str, Any]], viewer: User
) -> list[dict[str, Any]]:
    notice: list[dict[str, Any]] = []
    if action is not None and action.rows is not None:
        try:
            with transaction.atomic():  # a failed query must not spoil the caller's transaction
                return action.rows(read, viewer)
        except Exception:  # the page and Cancel must not depend on a module's code
            logger.exception("The Plan rows of the action %s failed", action_type)
            notice = [INCOMPLETE]
    title = action.title if action else "Operation"
    return [*notice, *(_general(title, effect) for effect in read)]


def _general(title: str, effect: dict[str, Any]) -> dict[str, Any]:
    """Only keys that are known: nothing of an effect is printed as it stands."""
    if effect.get("effect") != "server_change":
        return {"what": title, "file": "", "before": "", "after": str(effect.get("message") or "")}
    before, after = effect.get("before"), effect.get("after")
    if isinstance(before, list) or isinstance(after, list):
        old, new = before or [], after or []
        before, after = _parts(old, new, "dropped"), _parts(new, old, "added")
    return {
        "what": CHANGES.get(effect.get("what", ""), title),
        "file": effect.get("file") or "",
        "before": before or "",
        "after": after or "",
    }


def _parts(entries: list[str], other: list[str], change: str) -> list[dict[str, str]]:
    return [{"text": e, "change": "unchanged" if e in other else change} for e in entries]


def _reached(effects: list[dict[str, Any]], viewer: User) -> list[dict[str, Any]]:
    return [
        {
            "what": ALSO.format(text),
            "file": "",
            "before": "",
            "after": "",
            **({"production": True} if production else {}),
        }
        for text, production in also_affects(effects, viewer)
    ]


def also_affects(effects: list[dict[str, Any]], viewer: User) -> list[tuple[str, bool]]:
    """Whom a plan reaches beyond its targets, one entry each, in the words of this reader, with
    whether it is production: the tab Plan and the window Approve both say these."""
    shared, unassigned = reach(effects)
    names, others = planning.affected_each(set(shared), viewer)
    rest = [others] if others else []
    return [*names, *((text, False) for text in [*rest, *([UNPLACED] if unassigned else [])])]
