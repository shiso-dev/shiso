"""The views say New only where the API takes it."""

import pytest

from base.view_engine.registry import declarations
from tests.test_server_errors import api_as
from tests.test_u5b_e2e import make_admin


@pytest.mark.django_db(transaction=True, databases="__all__")
def test_no_model_that_takes_no_post_says_new_is_allowed():
    api = api_as(make_admin("creator"))
    said, asked = [], 0
    for declaration in declarations().values():
        model = getattr(declaration.view, "api", None)
        if model and (model.read_only or not model.creates):
            asked += 1
            views = api.get(f"/api/v1/views/{declaration.model.lower()}").json()
            if views["create"]["allowed"]:
                said.append(declaration.model)
    assert asked, "no such model was asked"
    assert not said
