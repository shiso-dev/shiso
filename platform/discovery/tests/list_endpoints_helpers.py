"""Helpers moved out of test_list_endpoints.py (MOD1 part 4b)."""

import uuid
from typing import Any

from base.accounts.api import RolesView
from base.accounts.models import ApiToken, Grant, Role, User
from base.accounts.people_api import ApiTokenViewSet, GrantViewSet, ServiceAccountViewSet
from base.tenancy.api import ClientViewSet, EnvironmentViewSet, ProjectViewSet
from base.tenancy.models import Client, Environment, Project
from discovery.api import ProposalViewSet, RelationViewSet, ResourceViewSet, ScanViewSet
from discovery.models import DriftProposal, Relation, Resource, Scan
from fleet.agents.api import HostViewSet
from fleet.agents.models import Host
from fleet.operations.api import OperationViewSet
from fleet.operations.models import Operation

CASES: dict[str, tuple[Any, Any]] = {
    "clients": (ClientViewSet, Client),
    "projects": (ProjectViewSet, Project),
    "environments": (EnvironmentViewSet, Environment),
    "hosts": (HostViewSet, Host),
    "scans": (ScanViewSet, Scan),
    "resources": (ResourceViewSet, Resource),
    "relations": (RelationViewSet, Relation),
    "proposals": (ProposalViewSet, DriftProposal),
    "operations": (OperationViewSet, Operation),
    "grants": (GrantViewSet, Grant),
    "roles": (RolesView, Role),
    "service-accounts": (ServiceAccountViewSet, User),
    "tokens": (ApiTokenViewSet, ApiToken),
}


def seed_page(case: str, w: Any) -> Any:
    _, model = CASES[case]
    qs = model.objects.all()
    if case == "service-accounts":
        qs = qs.filter(is_service_account=True)
    if case == "tokens":
        qs = qs.filter(service_account_id=w.a.sa["id"])
    template = qs.first()
    assert template is not None
    payload = {
        f.attname: getattr(template, f.attname) for f in model._meta.fields if not f.primary_key
    }
    copies = []
    for index in range(105):
        values = {**payload}
        for field in (
            "name",
            "slug",
            "username",
            "key",
            "identity",
            "prefix",
            "token_hash",
            "idempotency_key",
        ):
            if field in values:
                values[field] = f"z{index:06}" if field == "prefix" else f"Zebra-{index:03}"
        if case == "scans":
            op = Operation.objects.create(
                principal=w.admin,
                action_type="noop.echo",
                action_version=1,
                idempotency_key=uuid.uuid4().hex,
                request_hash="0" * 64,
                targets=[],
            )
            values["operation_id"] = op.pk
        if case == "relations":
            values["basis"] = f"Zebra-{index:03}"
            resource = Resource.objects.get(pk=template.source_id)
            resource.pk, resource._state.adding = None, True
            resource.identity = f"zebra-relation-{index}"
            resource.save()
            values["source_id"] = resource.pk
        copies.append(model(**values))
    model.objects.bulk_create(copies)
    return qs
