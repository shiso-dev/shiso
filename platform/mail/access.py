"""The one gate to a chatter: whoever can read the record, asked as the record's own API asks it.
A client or project, and a record of one (`chatter_of`), takes a grant that covers it itself
(`has_chatter`).

Every route goes through `readable`; the mention list, adding a follower and every notification
through `readers`, the same question about many people."""

from collections.abc import Callable, Iterable
from typing import Any

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import QuerySet, Value

from base.accounts.authority import TARGET_MODELS, AuthorityContext, covers_targets
from base.accounts.level_sets import LEVELS
from base.accounts.models import User
from base.tenancy.models import Client, Project
from base.view_engine import access
from base.view_engine.declarations import Chatter
from base.view_engine.registry import declarations

ACCOUNT = "accounts.user"  # the record label of a person's own account


def chatter_api(label: str) -> Any | None:
    """The model API of `label` (any case) when its form has a `<chatter/>`, else None."""
    for model, found in declarations().items():
        if model.lower() == label.lower():
            has = any(isinstance(node, Chatter) for node in found.form.children)
            return found.view.api if has else None
    return None


def readable_rows(api: Any, user: Any, ctx: AuthorityContext | None = None) -> QuerySet[Any]:
    """The records of `api` this person can open: its read check, record rules and archived rows."""
    ctx = ctx or AuthorityContext.for_user(user, api.capability)
    rows: QuerySet[Any] = api.rows(ctx, "retrieve")
    if api.read is not None and api.read(ctx, None):
        return rows.none()
    fields = {f.name for f in rows.model._meta.get_fields()} | set(rows.query.annotations)
    for rule in api.retired:
        if rule.flag in fields and not rule.list_only:
            rows = rows.filter(**{rule.flag: not rule.value})
    return rows


def _owner(record: Any) -> Any:
    """The record whose grants open the chatter: itself, or what `chatter_of` names."""
    field = getattr(record, "chatter_of", "")
    return getattr(record, field) if field else record


def has_chatter(ctx: AuthorityContext, record: Any) -> bool:
    """A person of one environment sees its client and project as the way there: their notes, which
    may be about other projects, stay closed. A model whose records people of several clients can
    open says itself whose notes they are (`chatter_open_to`)."""
    if hasattr(record, "chatter_open_to"):
        return bool(record.chatter_open_to(ctx))
    return not isinstance(_owner(record), (Client, Project)) or covered(ctx, record)


def readable(
    api: Any, user: Any, record_id: str, ctx: AuthorityContext | None = None
) -> Any | None:
    """The record, for a person who may open its chatter. `ctx`: theirs, if already asked."""
    ctx = ctx or AuthorityContext.for_user(user, api.capability)
    try:
        record = readable_rows(api, user, ctx).filter(pk=record_id).first()
    except (ValueError, ValidationError):  # not a key of this model
        return None
    return record if record is not None and has_chatter(ctx, record) else None


def readable_ids(api: Any, user: Any, ids: Iterable[str]) -> set[str]:
    """Of the records `ids`, those whose chatter this person may open: `readable` for many of them
    in a fixed number of queries.
    shortcut: a record that says itself whose notes it has is asked one by one, a few queries each;
    ask for many at once if people have hundreds of notifications about such records."""
    ctx = AuthorityContext.for_user(user, api.capability)
    rows = readable_rows(api, user, ctx)
    if hasattr(rows.model, "chatter_open_to"):
        return {str(row.pk) for row in rows.filter(pk__in=ids) if has_chatter(ctx, row)}
    reached = {Client: ctx.granted_client_ids, Project: ctx.granted_project_ids}
    if rows.model in reached and not ctx.is_administrator:  # `has_chatter`
        rows = rows.filter(pk__in=reached[rows.model])
    return {str(pk) for pk in rows.filter(pk__in=ids).values_list("pk", flat=True)}


def people() -> QuerySet[User]:
    """Who can be told: people who can sign in, never a service account or the system actor (an
    archived one)."""
    return User.objects.filter(
        is_active=True, is_archived=False, is_service_account=False
    ).order_by("username")


def covered(held: AuthorityContext, record: Any) -> bool:
    """True if the grants `held` was built from reach the record itself. The client or project a
    person sees only as the parent of an assigned environment is read, not covered."""
    record = _owner(record)
    for name, model in TARGET_MODELS.items():
        if isinstance(record, model):
            return covers_targets(held, [{"type": name, "id": record.pk}])
    return access.load().scoped(record._meta.label, held).filter(pk=record.pk).exists()


def may_write(
    ctx: AuthorityContext, record: Any, held_of: Callable[[str | None], AuthorityContext]
) -> bool:
    """Write access to this record: a grant that gives the model's write row must itself cover the
    record, so writing for one client changes nothing at another's. `held_of` is the person's
    authority for a permission."""
    rules = access.load()
    if ctx.is_administrator:
        return rules.refusal(record._meta.label, "write", ctx) is None
    for row in rules.rows.get(record._meta.label, ()):
        if "write" in row.flags and row.permission:  # a row for everyone makes nobody a manager
            permission = row.permission if row.permission in LEVELS else None
            held = held_of(permission)
            if access.who_passes(row.permission, row.level, held) and covered(held, record):
                return True
    return False


def readers(api: Any, record_id: str, among: Iterable[int] | None = None) -> list[User]:
    """The people (of the ids `among`, when given) who can read the record now: `readable` for each
    of them, in a fixed number of queries."""
    asked = list(people() if among is None else people().filter(pk__in=list(among)))
    model = apps.get_model(api.model)
    try:
        record = model(pk=model._meta.pk.to_python(record_id))
    except ValidationError:  # not a key of this model
        return []
    if getattr(model, "chatter_of", ""):  # its owner is read from the row
        record = model._default_manager.filter(pk=record.pk).first()
        if record is None:
            return []
    held = AuthorityContext.for_people(asked, api.capability)
    # Each person's own rules on the record; the row that comes back is the person's ID.
    # shortcut: the rules are put into words once per person (for 200 people about 2 seconds on a
    # busy laptop); ask once for people of equal rights if an installation has many hundreds.
    mine = [
        readable_rows(api, person, held[person.pk])
        .filter(pk=record.pk)
        .order_by()
        .prefetch_related(None)
        .annotate(_reader=Value(person.pk))
        .values_list("_reader", flat=True)
        for person in asked
        if has_chatter(held[person.pk], record)
    ]
    found = set(mine[0].union(*mine[1:], all=True)) if mine else set()
    return [person for person in asked if person.pk in found]


def person_name(person: User) -> str:
    return person.get_full_name() or person.username


def author_name(author: User | None) -> str:
    """Who wrote; "System" where no person is named, as the system actor itself is called."""
    return person_name(author) if author else "System"
