"""A refusal of a server can name another client's service or database. The operation keeps the
server's sentence only when it names nothing but the environment's own; an administrator always
reads it under the environment's readiness."""

import pytest

from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as
from discovery.models import Resource

from .deploy_check_helpers import OTHER_DATABASE, OTHER_SERVICE, World

pytestmark = pytest.mark.django_db

GENERAL = "The server refused. An administrator can read why under the environment's readiness."
OWN = [
    "odoo18.service runs as root: give the service a user of its own first",
    "odoo18.service does not name its odoo.conf: add -c /full/path/odoo.conf to its command",
    'the database "acme_prod", which /opt/acme/odoo.conf names, is not there',
]
OTHERS = [
    f"{OTHER_SERVICE} uses the same odoo.conf (/opt/acme/odoo.conf): give each a file of its own",
    f"the database {OTHER_DATABASE} is on the list of shiso-job-deploy-e999 too",
    'the role odoo18 reaches the database "nobody_knows" too',
    "odoo99.service runs as the same user odoo",
    "shiso-job-deploy-e999 belongs to another environment",
    "beta-odoo-1 mounts a folder of this environment too",
    "it lies in a folder with settings of other programs (/etc/odoo-beta/beta.conf)",
]


@pytest.fixture
def world(monkeypatch) -> World:
    world = World(monkeypatch)
    other = Resource.objects.get(kind="runtime", name=OTHER_SERVICE)
    other.status = {**other.status, "container": "beta-odoo-1"}  # as a container's is stored
    other.save(update_fields=["status"])
    return world


def everything_a_developer_reads(world: World, operation) -> str:
    response = api_as(world.developer()).get(f"/api/v1/models/operations.operation/{operation.pk}")
    assert response.status_code == 200, response.content
    history = AuditEvent.objects.filter(action__startswith="operation.").values()
    return f"{response.content.decode()} {list(history)}"


@pytest.mark.parametrize("sentence", OWN)
def test_a_refusal_about_the_environments_own_is_kept(world, sentence):
    operation, verdict = world.check(world.refused(sentence))
    assert verdict == {"outcome": "failed", "reason": sentence}
    assert operation.result["output"]["reason"] == sentence
    assert world.readiness(world.developer()).reasons == [sentence]


@pytest.mark.parametrize("sentence", OTHERS)
def test_a_refusal_that_may_name_others_is_for_administrators(world, sentence):
    operation, verdict = world.check(world.refused(sentence))
    assert verdict == {"outcome": "failed", "reason": GENERAL}
    assert operation.result["output"]["reason"] == GENERAL
    assert sentence not in everything_a_developer_reads(world, operation)
    assert world.readiness(world.developer()).reasons == [GENERAL]
    assert world.readiness(world.admin).reasons == [sentence]


def test_why_the_folders_cannot_change_is_filtered_the_same_way(world):
    answer = world.answer(addons_path=[], addons_path_reason=OTHERS[0])
    del answer["odoo_conf_fingerprint"]
    operation, _ = world.check(answer)
    assert operation.result["output"]["addons_path_reason"] == GENERAL
    assert OTHER_SERVICE not in everything_a_developer_reads(world, operation)
