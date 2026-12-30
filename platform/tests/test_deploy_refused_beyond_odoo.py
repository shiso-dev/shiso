"""What a server says about databases and roles that belong to no Odoo names those of other clients,
and without quotes: only an administrator reads it."""

import json
from pathlib import Path

import pytest

from .deploy_check_helpers import World

pytestmark = pytest.mark.django_db

GENERAL = "The server refused. An administrator can read why under the environment's readiness."
# The agent's own test reads the same file, so the words cannot change on one side only.
VECTOR = Path(__file__).resolve().parents[2] / "docs" / "protocol" / "vectors" / "beyond-odoo.json"
REFUSED = json.loads(VECTOR.read_text(encoding="utf-8"))["refusal"]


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
    said = REFUSED.format(found=found, environment=world.env.pk)
    operation, verdict = world.check(world.refused(said))
    assert verdict == {"outcome": "failed", "reason": GENERAL}
    assert "beta_books" not in str(operation.result)
    assert world.readiness(world.developer()).reasons == [GENERAL]
