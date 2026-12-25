"""Operations of a made-up action whose plan says whom a change reaches: the environments it is
`shared` with and whether something is `unassigned`, as a deploy's effects do."""

import copy
import uuid
from dataclasses import fields
from typing import Any

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Client, Environment, Project
from base.tests.approvals_helpers import allow
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.mfa_helpers import add_totp, clock, code_at
from fleet.operations import actions, services
from fleet.operations.models import Operation, PlanRevision

from .deploy_check_helpers import keep_the_connection

KEY = "test.shared_change"
URL = "/api/v1/models/operations.operation/"
# numbers that stand in no response by chance
OTHER_ID, THIRD_ID = 987654321, 876543219


class Shared:
    """Acme's three environments, one of Zulu's and one of Yankee's, and one action on them."""

    def __init__(self, monkeypatch: Any) -> None:
        self.monkeypatch = monkeypatch
        keep_the_connection(monkeypatch)
        self.a, a1 = self.owner("Acme", "acme-shop")
        self.z, z1 = self.owner("Zulu Holding", "zulu-project")
        self.y, y1 = self.owner("Yankee", "yankee-project")
        self.dev, self.stg, self.prod = (
            Environment.objects.create(project=a1, client=self.a, name=f"acme-{kind}", kind=kind)
            for kind in ("development", "staging", "production")
        )
        self.other = Environment.objects.create(
            pk=OTHER_ID, project=z1, client=self.z, name="zulu-box", kind="staging"
        )
        self.third = Environment.objects.create(
            pk=THIRD_ID, project=y1, client=self.y, name="yankee-box", kind="staging"
        )
        self.secrets: dict[int, str] = {}
        self.boss = self.person("boss", "administrator")
        self.box: list[Any] = []
        allow("operations")

    def owner(self, name: str, project: str) -> tuple[Client, Project]:
        client = Client.objects.create(name=name, slug=name.split()[0].lower())
        return client, Project.objects.create(client=client, name=project)

    def person(self, name: str, role: str, *clients: Client) -> User:
        user = make_user(name)
        for client in clients or (None,):
            Grant.objects.create(user=user, role=Role.objects.get(key=role), client=client)
        self.secrets[user.pk] = add_totp(user)
        return user

    def action(self, **more: Any) -> None:
        """The action under test. A field that `Action` does not have yet is left out, so that the
        test fails on what SHISO does."""

        def plan(targets: Any, arguments: Any, viewer: Any) -> list[dict[str, Any]]:
            for effect in self.box:
                if isinstance(effect, Exception):
                    raise effect
            return copy.deepcopy(self.box)

        given = {
            "title": "Change test", "version": 1, "validate": lambda a: a, "plan": plan,
            "requires_approval": True, "non_production_exempt": True,
            "target_types": frozenset({"environment"}), **more,
        }  # fmt: skip
        known = {f.name for f in fields(actions.Action)}
        action = actions.Action(**{k: v for k, v in given.items() if k in known})
        self.monkeypatch.setitem(actions.ACTIONS, KEY, action)

    def create(self, env: Environment, user: User | None = None, **arguments: Any) -> Operation:
        operation, _ = services.create_operation(
            user or self.boss, action_type=KEY, action_version=1, arguments=arguments,
            idempotency_key=uuid.uuid4().hex,
            targets=[{"type": "environment", "id": env.pk}],
        )  # fmt: skip
        return operation

    def approve(
        self, user: User, operation: Operation, revision: int = 1, *, code: bool = True
    ) -> Any:
        with clock():
            body: dict[str, Any] = {"plan_revision": revision}
            if code:
                body["code"] = code_at(self.secrets[user.pk])
            return api_as(user).post(
                f"{URL}{operation.pk}/actions/approve",
                body,
                format="json",
                HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex,
            )


def read(user: User, operation: Operation) -> Any:
    response = api_as(user).get(f"{URL}{operation.pk}")
    assert response.status_code == 200, response.content
    return response.json()


def restate(operation: Operation, effects: list[dict[str, Any]]) -> None:
    """A later plan version with these effects, stored as it stands."""
    latest = services.latest_revision(operation)
    content = {**latest.content, "effects": effects}
    PlanRevision.objects.create(
        operation=operation,
        number=latest.number + 1,
        content=content,
        digest=services.sha256_hex(content),
    )


def change(
    env: Environment, *shared: Environment, unassigned: bool = False, after: str = "20261224-2"
) -> dict[str, Any]:
    return {
        "effect": "server_change",
        "what": "release_link",
        "file": f"/opt/shiso/envs/{env.pk}/current",
        "before": "20261220-1",
        "after": after,
        "shared": [e.pk for e in shared],
        "unassigned": unassigned,
    }


def step(host_id: int, *shared: Environment, name: str = "first") -> dict[str, Any]:
    """An effect the worker hands to the agent."""
    return {
        "effect": "agent_task",
        "step_id": "step-1",
        "task_type": "noop.marker",
        "args": {"name": name},
        "resource": f"host:{host_id}",
        "host_id": host_id,
        "shared": [e.pk for e in shared],
        "unassigned": False,
    }
