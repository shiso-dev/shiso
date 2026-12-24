"""Administrator inventory writes, including every protected reverse foreign key."""

from typing import Any

from django.db.models import Count, Exists, IntegerField, OuterRef, Q, QuerySet, Subquery
from django.db.models.deletion import PROTECT
from django.db.models.fields.reverse_related import ManyToOneRel, OneToOneRel
from django.db.models.functions import Coalesce

from base.accounts import action_reasons as reasons
from base.accounts.authority import AuthorityContext


def with_delete_state(qs: QuerySet[Any]) -> QuerySet[Any]:
    references = Q(pk__isnull=True)  # false for every stored object
    counts = {}
    for index, relation in enumerate(qs.model._meta.get_fields(include_hidden=True)):
        if isinstance(relation, (ManyToOneRel, OneToOneRel)) and relation.on_delete is PROTECT:
            references |= Q(
                Exists(
                    relation.related_model._base_manager.filter(
                        **{relation.field.attname: OuterRef("pk")}
                    )
                )
            )
            counts[f"delete_reference_{index}"] = Coalesce(
                Subquery(
                    relation.related_model._base_manager.filter(
                        **{relation.field.attname: OuterRef("pk")}
                    )
                    .order_by()
                    .values(relation.field.attname)
                    .annotate(total=Count("pk"))
                    .values("total")[:1],
                    output_field=IntegerField(),
                ),
                0,
            )
    annotated: QuerySet[Any] = qs.annotate(has_protected_references=references, **counts)
    return annotated


def check_edit(ctx: AuthorityContext, obj: Any) -> str | None:
    return None if ctx.is_administrator else reasons.ADMINISTRATOR


def check_delete(ctx: AuthorityContext, obj: Any) -> str | None:
    return check_edit(ctx, obj) or check_references(ctx, obj)


def check_references(ctx: AuthorityContext, obj: Any) -> str | None:
    """The state rule of a delete: a protected reference blocks it, whoever asks."""
    blocked = getattr(obj, "has_protected_references", None)
    if blocked is None:
        obj = with_delete_state(type(obj).objects.filter(pk=obj.pk)).get()
        blocked = obj.has_protected_references
    if not blocked:
        return None
    relations = list(enumerate(obj._meta.get_fields(include_hidden=True)))
    priorities = {"project": 0, "environment": 1, "resource": 2, "operationtarget": 3}
    relations.sort(
        key=lambda item: priorities.get(getattr(item[1].related_model, "__name__", "").lower(), 4)
    )
    for index, relation in relations:
        if isinstance(relation, (ManyToOneRel, OneToOneRel)) and relation.on_delete is PROTECT:
            if count := getattr(obj, f"delete_reference_{index}", 0):
                return reasons.referenced(
                    str(obj._meta.verbose_name),
                    count,
                    str(relation.related_model._meta.verbose_name),
                    str(relation.related_model._meta.verbose_name_plural),
                    active=getattr(obj, "is_active", True),
                )
    return reasons.REFERENCED
