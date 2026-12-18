"""What each server shows about the clients behind it, read in the list query itself.

The client is derived, never typed (stored on the server as `sole_client` and `client_count`,
see `discovery.extensions`): the one client every adopted resource on the server belongs
to, "Several clients" when more than one does, "No client yet" when none is adopted. The name is
read through the caller's visible clients, so a client outside their scope is never named: the
server then reads "Several clients", which reveals nothing.
"""

from django.db.models import (
    Case,
    Count,
    F,
    IntegerField,
    OuterRef,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce

from base.accounts.authority import AuthorityContext, visible_clients
from base.tenancy.models import Client
from discovery.models import Resource
from discovery.visibility import visible_resources
from fleet.agents.models import Host

NO_CLIENT = "No client yet"
SEVERAL_CLIENTS = "Several clients"
GROUP_NONE, GROUP_SEVERAL = 0, -1  # `client` filter values beside real client ids


def with_client_summary(hosts: QuerySet[Host], ctx: AuthorityContext) -> QuerySet[Host]:
    adopted = Resource.objects.filter(host=OuterRef("pk"), environment__isnull=False)
    seen = adopted if ctx.is_administrator else adopted.filter(id__in=visible_resources(ctx))
    one = Subquery(
        visible_clients(ctx).filter(pk=OuterRef("sole_client")).values("pk")[:1],
        output_field=IntegerField(),
    )
    return (
        hosts.annotate(
            resource_count=Coalesce(
                Subquery(seen.order_by().values("host").annotate(n=Count("pk")).values("n")), 0
            ),
        )
        .annotate(client_shown=Case(When(client_count=1, then=one), output_field=IntegerField()))
        .annotate(
            client_group=Case(
                When(client_shown__isnull=False, then=F("client_shown")),
                When(client_count=0, then=Value(GROUP_NONE)),
                default=Value(GROUP_SEVERAL),
                output_field=IntegerField(),
            ),
            client_name=Case(
                When(
                    client_shown__isnull=False,
                    then=Subquery(
                        Client.objects.filter(pk=OuterRef("client_shown")).values("name")[:1]
                    ),
                ),
                When(client_count=0, then=Value(NO_CLIENT)),
                default=Value(SEVERAL_CLIENTS),
            ),
        )
    )
