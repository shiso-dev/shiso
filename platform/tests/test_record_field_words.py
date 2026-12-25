"""An empty required record field says what to choose, the same sentence for every model."""

import pytest
from rest_framework import serializers

from base.accounts.models import User
from base.view_engine.model_api import word_record_fields

pytestmark = pytest.mark.django_db


class Form(serializers.Serializer[User]):
    client = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    environment = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())


@pytest.mark.parametrize("data", [{"client": None, "environment": None}, {}])
def test_an_empty_record_field_says_what_to_choose(data):
    form = word_record_fields(Form(data=data))
    assert not form.is_valid()
    assert form.errors == {
        "client": ["Choose a client."],
        "environment": ["Choose an environment."],
    }
