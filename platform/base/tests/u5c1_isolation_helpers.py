"""Helpers moved out of test_u5c1_isolation.py (MOD1 part 4b)."""

import pytest

from base.tenancy.models import Client, Environment, Project


def env(project: Project, name: str, kind: str = "staging") -> Environment:
    return Environment.objects.create(project=project, client=project.client, name=name, kind=kind)


def project(client: Client, name: str) -> Project:
    return Project.objects.create(client=client, name=name)


@pytest.fixture
def acme() -> Client:
    return Client.objects.create(name="Acme", slug="acme")
