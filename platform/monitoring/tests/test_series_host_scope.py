"""M06-2 round 4 (B1): a `host:` series is read only by who may read servers, as the model API."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.permission_surface_helpers import principal
from fleet.tests.agents_helpers import make_agent

from .monitoring_helpers import agent_sample, run_partitions, series_points

pytestmark = pytest.mark.django_db

URL = "/api/v1/monitoring/series/?subject=host:{}&metric=host.cpu_permille&range=6h"


def host_with_sample() -> Any:
    agent, _ = make_agent()
    when = timezone.now() - timedelta(minutes=10)
    run_partitions(when)
    agent.on_samples([agent_sample(when, **{"host.cpu_permille": 777})], when)
    return agent.host


def test_an_administrator_reads_a_host_series():
    host = host_with_sample()
    response = api_as(make_admin()).get(URL.format(host.pk))
    assert response.status_code == 200, response.content
    assert 777 in {p["value"] for p in series_points(response)}


def test_a_client_person_and_a_person_with_no_grant_get_a_404(world):
    host = host_with_sample()
    for user in (principal(world), make_user("nogrants")):
        response = api_as(user).get(URL.format(host.pk))
        assert response.status_code == 404, response.content
