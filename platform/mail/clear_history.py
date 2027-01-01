"""Clear history: the record action that deletes a record's whole chatter (decision 0205).

Followers stay. One audit event names who, when, which record and the counts, never the content."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from itertools import batched
from typing import Any

from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response

from base import retention
from base.accounts import action_reasons as reasons
from base.accounts.authority import AuthorityContext, at_least
from base.audit import services as audit
from base.view_engine import access
from base.view_engine.access import covered
from base.view_engine.model_api import ModelAction
from mail import permission_keys, routing
from mail.access import has_chatter
from mail.models import Attachment, Message

REFUSED = reasons.NotAllowed("Your role does not allow clearing the history of this record.")
SERVICE_ACCOUNT = reasons.NotAllowed("A service account cannot clear a history.")
CHANGED = "The history changed since you confirmed. Check the new number and confirm again."


class ClearHistoryBody(serializers.Serializer[Any]):
    count = serializers.IntegerField(min_value=0)  # the entries the person confirmed


def check(ctx: AuthorityContext, record: Any) -> str | None:
    """The permission counts only where a grant that holds it covers this record: holding it for
    one client opens no other client's history. A model without a record rule belongs to no client
    (a server), so it takes the level `all`."""
    level = "assigned" if access.load().rules.get(record._meta.label) else "all"
    if not ctx.holds(permission_keys.MAIL_CLEAR_HISTORY, level):
        return REFUSED
    if ctx.holding(permission_keys.MAIL_CLEAR_HISTORY, at_least(level)).everywhere:
        return None
    if ctx.user().is_service_account:
        return SERVICE_ACCOUNT
    held = ctx.holding(permission_keys.MAIL_CLEAR_HISTORY)
    if not held.holds(permission_keys.MAIL_CLEAR_HISTORY, level):
        return REFUSED
    if not held.holds(permission_keys.MAIL_CLEAR_HISTORY, "all"):
        held = replace(held, ranks={})  # no other permission (to see servers) widens this one
    # who may not read all of its notes deletes none of them, and is not told how many there are
    return None if covered(held, record) and has_chatter(held, record) else REFUSED


def delete_messages(ids: Iterable[int]) -> None:
    """Delete these messages a batch at a time, so that the rows of a long history are not all
    collected at once. No commit in between: the caller holds the transaction."""
    for batch in batched(ids, retention.BATCH_SIZE):
        routing.withdraw(batch)
        Message.objects.filter(pk__in=batch).delete()


def run(request: Request, record: Any, data: dict[str, Any]) -> Response:
    # The ids are locked and only they are deleted: a post that arrives meanwhile stays.
    entries = dict(
        Message.objects.select_for_update()
        .filter(model=record._meta.label_lower, record_id=str(record.pk))
        .values_list("pk", "kind")
    )
    if len(entries) != data["count"]:
        return Response({"detail": CHANGED, "count": len(entries)}, status=409)
    kinds = Counter(entries.values())
    detail = {
        "messages": kinds[Message.Kind.MESSAGE],
        "notes": kinds[Message.Kind.NOTE],
        "changes": kinds[Message.Kind.TRACKING],
        "attachments": Attachment.objects.filter(message__in=entries).count(),
    }
    delete_messages(entries)
    audit.record(request.user, "mail.history_cleared", record, detail=detail)  # type: ignore[arg-type]
    return Response({"count": len(entries)})


# `read`: the permission decides, not the model's write row.
ACTION = ModelAction(
    key="clear_history", check=check, run=run, arguments=ClearHistoryBody, operation="read"
)
