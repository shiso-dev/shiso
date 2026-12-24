"""P11: append-only audit events with allowlist redaction (real PostgreSQL)."""

import os
import uuid

import psycopg
import pytest
from django.core.exceptions import PermissionDenied

from base.accounts import services
from base.accounts.models import Grant, Role
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.tenancy.models import Client

from .db_roles_helpers import _manage, migrate_conn  # noqa: F401
from .invitations_grants_helpers import api_as, make_admin, make_user

pytestmark = pytest.mark.django_db


def test_runtime_role_can_insert_and_select_but_not_update_or_delete_audit_rows(migrate_conn):  # noqa: F811
    # The real dev database as scripts/migrate.sh leaves it (default privileges exist only there).
    proc = _manage(
        "migrate",
        SHISO_DB_USER="shiso_migrate",
        SHISO_DB_PASSWORD=os.environ["SHISO_MIGRATE_DB_PASSWORD"],
    )
    assert proc.returncode == 0, proc.stderr
    action = f"p11-{uuid.uuid4().hex[:8]}"
    with psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=os.environ["SHISO_DB_NAME"],
        user="shiso_app",
        password=os.environ["SHISO_DB_PASSWORD"],
        autocommit=True,
    ) as app:
        app.execute(
            "INSERT INTO audit_auditevent (occurred_at, action, target_type, target_id, outcome,"
            " correlation_id, policy_revision, detail) VALUES (now(), %s, '', '', 'success', '',"
            " '', '{}')",
            [action],
        )
        assert app.execute(
            "SELECT action FROM audit_auditevent WHERE action = %s", [action]
        ).fetchall() == [(action,)]
        for sql in (
            "UPDATE audit_auditevent SET outcome = 'failed' WHERE action = %s",
            "DELETE FROM audit_auditevent WHERE action = %s",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app.execute(sql, [action])
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app.execute("TRUNCATE audit_auditevent")
    # Retention-style cleanup belongs to the migrate role.
    migrate_conn.execute("DELETE FROM audit_auditevent WHERE action = %s", [action])


def test_only_allowlisted_keys_and_plain_values_are_stored():
    canary = "canary-secret-7f3a91"
    user = make_user("someone")
    event = audit.record(
        None,
        "invitation.created",
        user,
        detail={
            "username": "x",
            "password": canary,
            "token": canary,
            "nested": {"username": canary},
        },
    )
    event.refresh_from_db()
    assert event.detail == {"username": "x"}
    assert canary not in str(AuditEvent.objects.values().get(pk=event.pk))
    # A value of an allowed key that is not str/int/bool/None is dropped too.
    bad = audit.record(None, "invitation.created", user, detail={"username": {"p": canary}})
    assert AuditEvent.objects.get(pk=bad.pk).detail == {}
    # An action with no allowlist entry stores no detail at all.
    other = audit.record(None, "something.new", user, detail={"username": canary})
    assert AuditEvent.objects.get(pk=other.pk).detail == {}


def test_invitation_and_grant_changes_are_audited():
    admin = make_admin()
    acme = Client.objects.create(name="Acme", slug="acme")
    invited, _ = services.create_invitation(admin, "new@example.com", "newbie")
    grant = services.create_grant(admin, invited, Role.objects.get(key="developer"), acme)
    grant_id = str(grant.pk)
    services.revoke_grant(admin, grant)

    person, invite, created, revoked = AuditEvent.objects.order_by("id")
    assert (person.action, person.target_id) == ("person.created", str(invited.pk))
    assert (invite.actor, invite.action, invite.target_type, invite.target_id, invite.outcome) == (
        admin, "invitation.created", "accounts.user", str(invited.pk), "success",
    )  # fmt: skip
    assert invite.detail == {"username": "newbie"}
    expected = {"role": "developer", "scope_type": "client", "scope_id": acme.pk}
    expected["user_id"] = invited.pk
    for event, action in ((created, "grant.created"), (revoked, "grant.revoked")):
        assert (event.actor, event.action, event.target_type, event.target_id) == (
            admin, action, "accounts.grant", grant_id,
        )  # fmt: skip
        assert event.client is None and event.detail == expected


# Not transaction=True (its flush would wipe the seeded roles for later tests). The service's own
# atomic block is a savepoint here: an event written inside it would be rolled back with it.
def test_denied_attempts_persist_even_though_the_action_rolled_back():
    make_admin()
    dev = make_user("dev")
    target = make_user("target")
    role = Role.objects.get(key="developer")
    with pytest.raises(PermissionDenied):
        services.create_grant(dev, target, role, Client.objects.create(name="A", slug="a"))
    with pytest.raises(PermissionDenied):
        services.create_invitation(dev, "x@example.com", "x")
    assert not Grant.objects.filter(user=target).exists()
    assert list(
        AuditEvent.objects.order_by("id").values_list("actor__username", "action", "outcome")
    ) == [
        ("dev", "grant.created", "denied"),
        ("dev", "invitation.created", "denied"),
    ]


def test_api_denial_for_a_non_admin_is_audited():
    dev = make_user("dev")
    response = api_as(dev).post("/api/v1/models/accounts.grant/", {}, format="json")
    assert response.status_code == 403
    event = AuditEvent.objects.get()
    assert (event.actor, event.action, event.outcome) == (dev, "api.denied", "denied")
    assert (event.target_type, event.target_id) == ("endpoint", "/api/v1/models/accounts.grant/")


@pytest.mark.django_db
def test_a_type_that_a_module_adds_later_keeps_its_details():
    """Something audited while modules load reads the list before the last module adds to it."""
    from base.audit.models import AuditEventType
    from base.audit.services import _redact

    assert _redact("later.added", {"name": "x"}) == {}
    AuditEventType.objects.create(action="later.added", detail_keys=["name"])
    assert _redact("later.added", {"name": "x"}) == {"name": "x"}
