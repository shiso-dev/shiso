"""m02_world: the part that needs base (MOD1 part 4b)."""

import uuid
from dataclasses import dataclass, field
from typing import Any

from rest_framework.test import APIClient

from base.accounts.models import Role, User

from .invitations_grants_helpers import make_user
from .model_urls import model_url

"""Shared world and helpers for the M02 exit gate (`test_m02_gate.py`).

The world is built through the public API wherever one exists: an administrator creates two
clients with a project and two environments each, the grants, a service account per client and
an API token. Only user rows (and their TOTP) are created directly, because invitations need a
browser to be activated. Humans use real sessions (`force_login`: the MFA middleware and
SessionAuthentication run); service accounts use a real `Authorization: Bearer` token.
"""


Resp = Any  # a DRF test response (django-stubs types it as a private subclass)


MODEL_BACKEND = "django.contrib.auth.backends.ModelBackend"


def ensure_roles() -> None:
    """A transactional test's flush wipes every row the data files loaded; Django sends
    `post_migrate` after the flush, which loads them again. This is the safety net for a run
    where that signal was inhibited: load the data files when the roles are missing."""
    if not Role.objects.exists():
        from base.view_engine import data_files

        data_files.load_data()


def session_client(user: User) -> APIClient:
    api = APIClient()
    api.force_login(user, backend=MODEL_BACKEND)
    return api


def bearer_client(raw: str) -> APIClient:
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    return api


def ok(response: Resp, status: int = 200) -> Any:
    assert response.status_code == status, (response.status_code, response.content[:300])
    if not response.content:
        return None
    data = response.json()
    if isinstance(data, dict) and set(data) == {"count", "next", "previous", "results"}:
        results = data["results"]
        while data["next"]:
            page = response.client.get(data["next"])
            assert page.status_code == 200, page.content[:300]
            data = page.json()
            results.extend(data["results"])
        return results
    return data


@dataclass
class Side:
    """One client's slice of the world."""

    client: dict[str, Any]
    project: dict[str, Any]
    envs: dict[str, dict[str, Any]]  # "prod" / "staging"
    dev: User
    dev_api: APIClient
    sa: dict[str, Any]
    sa_token_id: int
    sa_raw: str
    sa_api: APIClient
    host: dict[str, Any]  # partner-level infrastructure: no tenant may reach it
    operation_id: str = ""
    scan_id: int = 0  # C3 inventory: a scan of the host, two adopted resources, a relation, drift
    resource_id: int = 0
    proposal_id: int = 0
    incident_id: int = 0
    backup_id: int = 0
    repository_id: int = 0
    branch_id: int = 0
    commit_id: int = 0
    deployment_id: int = 0
    environment_branch_id: int = 0
    backup_destination_id: int = 0
    legacy_server_id: int = 0  # a PostgreSQL server holding two clients' databases
    saved_filter_id: int = 0
    navigation_entry_id: int = 0
    trusted_browser_id: int = 0
    user_session_id: int = 0
    server_error_id: str = ""
    chatter_message_id: int = 0  # a message with a file on the client's project
    chatter_file_id: int = 0
    notification_id: int = 0  # what the developer was told about that project
    log_subject: str = ""
    log_source: str = ""
    grant_ids: list[int] = field(default_factory=list)  # the developer's and the service account's


@dataclass
class World:
    tag: str
    admin: User
    approver: User  # a second administrator (the last one's grant cannot be revoked)
    admin_api: APIClient
    approver_api: APIClient
    a: Side
    b: Side
    proj_user: User  # developer scoped to project A only
    proj_api: APIClient
    marker: str  # appears in every name of client B

    def create_operation(
        self, api: APIClient, env: dict[str, Any], message: str = "hi", key: str | None = None
    ) -> Resp:
        return api.post(
            "/api/v1/models/operations.operation/",
            {
                "action_type": "noop.echo",
                "action_version": 1,
                "targets": [{"type": "environment", "id": env["id"]}],
                "arguments": {"message": message},
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY=key or uuid.uuid4().hex,
        )

    def new_operation(self, api: APIClient, env: dict[str, Any], message: str = "hi") -> str:
        return str(ok(self.create_operation(api, env, message), 202)["id"])

    def grant_id(self, user_id: int) -> int:
        rows = ok(self.admin_api.get("/api/v1/models/accounts.grant/"))
        (grant,) = [g for g in rows if g["user"] == user_id]
        return int(grant["id"])


def _side(admin_api: APIClient, name: str) -> Side:
    def post(path: str, body: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = ok(admin_api.post(model_url(path), body, format="json"), 201)
        return result

    client = post("clients", {"name": name, "slug": name})
    project = post("projects", {"client": client["id"], "name": f"{name}-billing"})
    envs = {
        kind: post(
            "environments",
            {"project": project["id"], "name": f"{name}-{kind}", "kind": kind},
        )
        for kind in ("production", "staging")
    }
    envs = {"prod": envs["production"], "staging": envs["staging"]}
    dev = make_user(f"dev-{name}")
    developer = {"role": "developer"}
    grants = [
        post("grants", {"user": dev.pk, "client": client["id"], **developer}),
    ]
    sa = post("service-accounts", {"name": f"{name}-ci", "owner": dev.pk})
    grants.append(post("grants", {"user": sa["id"], "client": client["id"], **developer}))
    token = post("models/accounts.apitoken/", {"service_account": sa["id"]})
    host = post("hosts", {"name": f"{name}-host"})
    return Side(
        client=client,
        project=project,
        envs=envs,
        dev=dev,
        dev_api=session_client(dev),
        sa=sa,
        sa_token_id=token["id"],
        sa_raw=token["token"],
        sa_api=bearer_client(token["token"]),
        host=host,
        grant_ids=[g["id"] for g in grants],
    )
