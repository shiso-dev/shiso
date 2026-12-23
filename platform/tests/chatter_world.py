"""Two clients, one consultant scoped to each, and an administrator, for the chatter tests.

The API the tests fix: `/api/v1/mail/threads/<model>/<id>/` with `messages/`, `followers/`,
`mentions/` and `attachments/`; `/api/v1/mail/messages/<id>/`; and
`/api/v1/mail/attachments/<id>/download` and `/preview`."""

from types import SimpleNamespace
from typing import Any

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tracking import track

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


def staff(name: str, client: Client, role: str = "developer") -> User:
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key=role), client=client)
    return user


def build() -> Any:
    admin = make_admin("chatter-boss")
    made = {}
    for letter in "ab":
        client = Client.objects.create(name=f"Client {letter}", slug=f"client-{letter}")
        project = Project.objects.create(client=client, name=f"Project {letter}")
        env = Environment.objects.create(
            project=project, client=client, name=f"Env {letter}", kind="staging"
        )
        for row in (client, project, env):
            track(row, admin)
        made[letter] = SimpleNamespace(client=client, project=project, env=env)
    return SimpleNamespace(
        admin=admin,
        a=made["a"],
        b=made["b"],
        ann=staff("ann", made["a"].client),
        amy=staff("amy", made["a"].client),
        bob=staff("bob", made["b"].client),
    )


def role(name: str, *capabilities: str) -> Role:
    from base.accounts.models import RoleCapability

    made = Role.objects.create(key=name, name=name.title())
    track(made, None)
    for capability in capabilities:
        RoleCapability.objects.create(role=made, capability=capability, level="assigned")
    return made


def incident(env: Environment, admin: User | None) -> Any:
    from django.utils import timezone

    from monitoring.models import AlertRule, Incident

    rule, now = AlertRule.objects.order_by("pk")[0], timezone.now()
    made = Incident.objects.create(
        rule=rule, environment=env, severity=rule.severity, subject="Down",
        opened_at=now, last_seen_at=now,
    )  # fmt: skip
    track(made, admin)
    return made


def url(record: Any, part: str) -> str:
    return f"/api/v1/mail/threads/{record._meta.label_lower}/{record.pk}/{part}/"


def post(user: User, record: Any, body: str = "hello", kind: str = "message", **extra: Any) -> Any:
    shape = "multipart" if "files" in extra else "json"
    return api_as(user).post(
        url(record, "messages"), {"body": body, "kind": kind, **extra}, format=shape
    )


def message_url(pk: Any) -> str:
    return f"/api/v1/mail/messages/{pk}/"


def action_url(record: Any, name: str = "clear_history") -> str:
    return f"/api/v1/models/{record._meta.label_lower}/{record.pk}/actions/{name}"


def entries(record: Any) -> Any:
    from mail.models import Message

    return Message.objects.filter(model=record._meta.label_lower, record_id=str(record.pk))


def notified(message_id: Any) -> set[str]:
    from mail.models import Notification

    found = Notification.objects.filter(message_id=message_id)
    return set(found.values_list("person__username", flat=True))
