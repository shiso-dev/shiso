"""Helpers moved out of test_operations.py (MOD1 part 4b)."""

from typing import Any

from rest_framework.test import APIClient

URL = "/api/v1/models/operations.operation/"


def body(message: str = "hello", targets=None, **extra) -> dict[str, Any]:
    return {
        "action_type": "noop.echo",
        "action_version": 1,
        "targets": [{"type": "client", "id": 0}] if targets is None else targets,
        "arguments": {"message": message},
    } | extra


def post(api: APIClient, payload: dict[str, Any], key: str | None = "k1"):
    headers: dict[str, Any] = {} if key is None else {"HTTP_IDEMPOTENCY_KEY": key}
    return api.post(URL, payload, format="json", **headers)


def client_target(client) -> dict[str, Any]:
    return {"type": "client", "id": client.pk}


def project_target(project) -> dict[str, Any]:
    return {"type": "project", "id": project.pk}


def env_target(env) -> dict[str, Any]:
    return {"type": "environment", "id": env.pk}
