"""Names that only SHISO's own code uses (`base.vault.services.RESERVED`): the Secrets screen and
its API neither show nor change them, for an administrator too."""

import pytest

from base.tests.authority_helpers import api_as
from base.tests.invitations_grants_helpers import make_admin
from base.vault import services as vault
from base.vault.models import Secret

pytestmark = pytest.mark.django_db

LIST = "/api/v1/models/vault.secret/"
NAMES = ["shiso:server_config.signing_key", "shiso:source.key.1", "shiso:backup.repository.7"]


@pytest.fixture
def admin():
    vault.store(None, "smtp.password", "a person's own")
    return api_as(make_admin("vault-boss"))


@pytest.mark.parametrize("name", NAMES)
def test_a_reserved_name_is_not_shown_replaced_or_deleted(admin, name):
    secret = vault.store(None, name, "the-value", "what it is for")
    searches = [{}, {"search": "shiso"}, {"ordering": "-name"}]
    for query in searches:
        answer = admin.get(LIST, query)
        assert answer.status_code == 200, (query, answer.content)
        assert name not in answer.content.decode()
    assert "smtp.password" in admin.get(LIST).content.decode()
    detail = f"{LIST}{secret.pk}"
    assert admin.get(detail).status_code == 404
    assert admin.patch(detail, {"value": "mine"}, format="json").status_code == 404
    assert admin.put(detail, {"name": name, "value": "mine"}, format="json").status_code == 404
    assert admin.delete(detail).status_code == 404
    assert vault.get(name) == "the-value"


@pytest.mark.parametrize("name", [*NAMES, "shiso:", "a:b", "SHISO:x", " shiso:x", "shiso:x\n"])
def test_a_reserved_name_cannot_be_made_by_a_person(admin, name):
    before = set(Secret.objects.values_list("name", flat=True))
    answer = admin.post(LIST, {"name": name, "value": "mine"}, format="json")
    assert answer.status_code == 400
    assert set(Secret.objects.values_list("name", flat=True)) == before


def test_a_reserved_name_that_exists_is_not_replaced_by_making_it_again(admin):
    vault.store(None, NAMES[0], "the-value")
    assert admin.post(LIST, {"name": NAMES[0], "value": "mine"}, format="json").status_code == 400
    assert vault.get(NAMES[0]) == "the-value"


def test_names_a_person_may_use_stay_as_they_were(admin):
    for name in ("shiso", "shiso.server_config.signing_key", "x.shiso-y_z"):
        made = admin.post(LIST, {"name": name, "value": "mine"}, format="json")
        assert made.status_code == 201, made.content
        assert admin.get(f"{LIST}{made.json()['id']}").status_code == 200
