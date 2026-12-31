"""Discovery: what scans found and nobody has adopted yet, across the servers the caller may
review (decision 0127). A list only; a found item opens in its server's workspace."""

from django.db.models import Case, F, IntegerField, QuerySet, Value, When

from base.accounts.authority import AuthorityContext
from base.view_engine.model_api import ModelAPI, model_viewset
from discovery import adoption
from discovery.api import INVENTORY, ResourceSerializer, shaped
from discovery.models import Resource
from discovery.observation import with_observation


def candidate_shape(found: QuerySet[Resource], adopt: AuthorityContext) -> QuerySet[Resource]:
    return (
        with_observation(adoption.with_action_visibility(found, adopt))
        .annotate(
            host_name=F("host__name"),  # searchable: the list finds items by server too
            problem=Case(
                When(derived__isolation="needs_separation", then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
        )
        .order_by("-first_seen", "id")
    )


CANDIDATE_API = ModelAPI(
    model="discovery.Candidate",
    no_new="Scanning a server lists here what can be adopted.",
    list_serializer=ResourceSerializer,
    detail_serializer=ResourceSerializer,
    list_only=True,
    filter_params={"host": "host_id"},
    filter_text={"kind": "kind"},
    ordering=("-first_seen", "id"),  # newest first; "problem" stays an order-by-column
    ordering_fields=("id", "name", "kind", "first_seen", "problem"),
    search_fields=("name", "identity", "kind", "flavor", "host_name"),  # found items by server
    **{**INVENTORY, "declared": True},
)
DiscoveryViewSet = model_viewset(CANDIDATE_API, **shaped(candidate_shape))
