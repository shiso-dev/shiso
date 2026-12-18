from base.http import Controller, route
from fleet.operations.audit_api import OperationAuditView
from fleet.operations.lease_api import LeaseReconcileView


class Operations(Controller):
    """The lease and audit routes are special routes (0154, point 6): neither is a record or a
    list of one model."""

    lease_reconcile = route(
        "api/v1/leases/reconcile", name="lease-reconcile", view=LeaseReconcileView.as_view()
    )
    audit_events = route(
        "api/v1/operations/<uuid:pk>/audit-events",
        name="operation-audit-events",
        view=OperationAuditView.as_view(),
    )
