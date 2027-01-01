"""User-facing action reasons (spec-wording rule 10); never expose capability keys."""


class NotAllowed(str):
    """The person's role refuses it, not the record's state: answered 403 (never 409), and marked
    `hidden` on a record so the browser leaves the action out."""


class Missing(NotAllowed):
    """A refusal that names the permission the person lacks: they may know the thing is there, so
    the page says it in one quiet line where the button would stand."""


def missing(permission: str, what: str) -> Missing:
    from base.accounts import level_sets

    name = level_sets.CAPABILITY_LABELS[permission]
    return Missing(f"Only people with the permission {name} can {what}.")


ADMINISTRATOR = NotAllowed("Only an administrator can make this change.")
REFERENCED = "This object is still referenced and cannot be deleted."


VERBS = {"create": "adding", "write": "editing", "unlink": "deleting", "read": "viewing"}


def not_allowed(operation: str, model: str) -> NotAllowed:
    """The refusal for a permission row (decision 0161 point 23): verb from the access operation,
    object from the model's `verbose_name_plural`."""
    from django.apps import apps

    plural = str(apps.get_model(model)._meta.verbose_name_plural).lower()
    return NotAllowed(f"Your role does not allow {VERBS[operation]} {plural}.")


def referenced(noun: str, count: int, singular: str, plural: str, active: bool = True) -> str:
    """The server names the protected child in words, including singular grammar."""
    if singular == "operation target":
        return (
            f"This {noun} is used by {count} {'operation' if count == 1 else 'operations'}. "
            "Its history must be kept."
        )
    if noun == "client":  # a client with history is archived, never deleted (decision 0176 Q3)
        has = f"This client still has {count} {singular if count == 1 else plural}."
        # a deactivated client has no Deactivate to choose
        return f"{has} Archive it instead: choose Deactivate." if active else has
    if singular == "grant":
        return (
            f"This {noun} still has {count} access {'rule' if count == 1 else 'rules'}. "
            f"Remove {'it' if count == 1 else 'them'} first."
        )
    return (
        f"This {noun} still has {count} {singular if count == 1 else plural}. "
        f"Delete or move {'it' if count == 1 else 'them'} first."
    )


LAST_ADMINISTRATOR = "You cannot remove the last administrator's access."
SELF_DEACTIVATE = "You cannot deactivate yourself."
LAST_ADMINISTRATOR_DEACTIVATE = "You cannot deactivate the last administrator."
SELF_RESET = "You cannot reset your own sign-in. Ask another administrator."
SERVICE_ACCOUNT = "This action requires a service account."
HOST_REVOKED = "A revoked host cannot be enrolled."
ADOPTION = NotAllowed("Your role does not allow adopting databases.")
HOST_RESOURCE = NotAllowed("Only an administrator can change host-level resources.")
OUTSIDE_SCOPE = NotAllowed("This object is outside your access for this action.")
RESOURCE_STATE = "This action is not available with the resource's current status."
PROPOSAL_STATE = "Only an open suggested change on a managed resource can be resolved."
PROPOSAL_STALE = "The resource changed since this suggestion was made; reject the suggestion."
APPROVAL = NotAllowed("Your role does not allow approving changes over every target.")
OPERATION_STATE = "This operation cannot be approved with its current status."
OPERATION_HISTORY = "Operations are kept as history and cannot be deleted."
READ_ONLY = "This record is read only."
SCAN_ROLE = NotAllowed("Your role does not allow scanning servers.")
SCAN_RUNNING = "A scan is already running on this server."
HOST_NOT_ENROLLED = "Only an enrolled server can be scanned."
HOST_ALREADY_REVOKED = "This server is already revoked."
ROLE_PERMISSIONS = "Only an administrator can change role permissions."
SHARED_FILTERS = "Only an administrator can change shared filters."
ADMINISTRATOR_ROLE_REQUIRED = NotAllowed("Administrator role required.")
PLAN_PRINCIPAL = NotAllowed("Only the person who requested this operation can revise its plan.")
ADMINISTRATOR_ROLE_FIXED = (
    "The Administrator role's permissions are fixed so that someone can always manage access."
)
OVERRIDE_ADMINISTRATOR = "An administrator's permissions are fixed. Change their access instead."
OVERRIDE_SERVICE_ACCOUNT = "A service account takes its permissions from its role and its owner."
OVERRIDE_ARCHIVED = "A former client user cannot be given permissions."
SELF_APPROVAL = "Waits for somebody else who may approve, because you asked for it."
SELF_APPROVAL_NOBODY = (
    "You asked for this operation and nobody else may approve it. "
    "Give somebody else the permission to approve, "
    'or switch off "The approver must be someone else".'
)
# Who decides too late reads what has happened meanwhile, by the operation's state.
DECIDED_TOO_LATE = {
    "requested": "Its plan is not ready yet.",
    "planning": "Its plan is not ready yet.",
    "rejected": "Somebody else has already rejected this operation.",
    "queued": "It is already queued.",
    "running": "It is already running.",
    "verifying": "It is already running.",
    "canceling": "It is already being cancelled.",
    "canceled": "It is already cancelled.",
    "succeeded": "It has already run and succeeded.",
    "failed": "It has already failed.",
    "needs_attention": "It needs attention now, so there is nothing left to decide.",
}
CANCEL_PRINCIPAL = NotAllowed(
    "Only the person who asked for this operation can cancel it. "
    "Once it is rejected, an administrator can too."
)
DEAL_WITH_STATE = "Only a failed operation, or one that needs attention, can be dealt with once."
DEAL_WITH_ENDED = "A later one succeeded, so it is no longer on Attention."
DEAL_WITH_RIGHT = NotAllowed("Only who may request this operation can mark it as dealt with.")
CANCEL_RIGHT = NotAllowed("Your role does not allow stopping this operation.")
CANCEL_STATE = "This operation can only be cancelled before its work starts."
REVISE_STATE = "The plan of this operation can no longer be changed."
PLAN_UNCHANGED = (
    "The plan is the same as the one that was rejected, so it was not sent. "
    "Close this window, choose “Cancel operation” on the page, and ask again when it may run."
)
FAIL_STATE = "Only an operation that needs attention can be closed as failed."
RETRY_STATE = "Only an operation that needs attention can be retried."
RETRY_UNKNOWN = (
    "The agent may already have done this step and cannot say, so it will not be run again. "
    "Close the operation as failed, or reconcile the lease, once you know what happened."
)
RETRY_LEASE = (
    "The lease this step was issued under has lapsed and nothing ran. "
    "Close the operation as failed and ask again."
)
RETRY_BLOCKED = "A resource this step needs awaits reconciliation. Reconcile its lease first."
RETRY_NO_STEP = "This operation has no step to run again."
RETRY_SERVICE = "A service action is not run again as it was. Ask for the action again."
RECONCILE_NOTHING = "No resource of this operation awaits reconciliation."
