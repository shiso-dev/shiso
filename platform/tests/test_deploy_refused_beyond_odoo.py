"""What a server says about databases and roles that belong to no Odoo names those of other clients, and
without quotes: only an administrator reads it."""

import pytest

from .deploy_check_helpers import World

pytestmark = pytest.mark.django_db

GENERAL = "The server refused. An administrator can read why under the environment's readiness."
REFUSED = (
    "code that is deployed here could reach what belongs to no Odoo, or nobody can see it: {}. Close it, or allow "
    "it on this server: sudo shiso-agent job allow databases --environment {}"
)


@pytest.mark.parametrize(
    "found",
    [
        "the database beta_books of odoo18.service is no database of an Odoo's",
        "nobody can say whether the database beta_books is an Odoo's: it does not answer",
        "the role odoo is a superuser: he reaches every database of this PostgreSQL",
        "odoo can log in to the PostgreSQL at port 5432 as the role beta_books",
    ],
)
def test_who_else_is_on_the_server_reads_only_an_administrator(monkeypatch, found):
    world = World(monkeypatch)
    said = REFUSED.format(found, world.env.pk)
    operation, verdict = world.check(world.refused(said))
    assert verdict == {"outcome": "failed", "reason": GENERAL}
    assert "beta_books" not in str(operation.result)
    assert world.readiness(world.developer()).reasons == [GENERAL]
