"""Helpers moved out of test_authority.py (MOD1 part 4b)."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from allauth.mfa.models import Authenticator
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Client, Environment, Project
from base.tracking import track

from .mfa_helpers import add_totp


def make_user(username: str) -> User:
    user = User.objects.create(username=username, email=f"{username}@example.com")  # no password
    add_totp(user)  # every person has two-step sign-in (0181)
    return user


def grant(user: User, role: str, **scope) -> Grant:
    return Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope)


def api_as(user: User) -> APIClient:
    api = APIClient()
    api.force_authenticate(user)
    return api


@pytest.fixture
def world() -> SimpleNamespace:
    """Clients A and B; A has two projects, B has one; every project has environments."""
    a, b = Client.objects.create(name="A", slug="a"), Client.objects.create(name="B", slug="b")
    a1, a2 = (
        Project.objects.create(client=a, name="A1"),
        Project.objects.create(client=a, name="A2"),
    )
    b1 = Project.objects.create(client=b, name="B1")

    def env(project: Project, name: str, kind: str = "staging") -> Environment:
        return Environment.objects.create(
            project=project, client=project.client, name=name, kind=kind
        )

    envs = {
        "A1-prod": env(a1, "A1-prod", "production"),
        "A1-stg": env(a1, "A1-stg"),
        "A2-stg": env(a2, "A2-stg"),
        "B1-prod": env(b1, "B1-prod", "production"),
        "B1-stg": env(b1, "B1-stg"),
    }
    return SimpleNamespace(a=a, b=b, a1=a1, a2=a2, b1=b1, envs=envs)


@pytest.fixture
def users(world) -> dict[str, User]:
    admin = make_user("admin")
    grant(admin, "administrator")
    add_totp(admin)  # administrator authority needs MFA (P08)
    no_mfa = make_user("nomfa")
    Authenticator.objects.filter(user=no_mfa).delete()
    grant(no_mfa, "administrator")
    client_a, project_a1, env_a1_stg = make_user("clienta"), make_user("proja1"), make_user("enva1")
    grant(client_a, "developer", client=world.a)
    grant(project_a1, "developer", project=world.a1)
    grant(env_a1_stg, "developer", environment=world.envs["A1-stg"])
    expired = make_user("expired")
    grant(expired, "developer", client=world.a, expires_at=timezone.now() - timedelta(days=1))
    inactive = make_user("inactive")
    grant(inactive, "developer", client=world.a)
    inactive.is_active = False
    inactive.save()
    track(inactive, None)
    return {
        "admin": admin, "nomfa": no_mfa, "client_a": client_a, "project_a1": project_a1,
        "env_a1_stg": env_a1_stg, "expired": expired, "inactive": inactive,
        "nobody": make_user("nobody"),
    }  # fmt: skip
