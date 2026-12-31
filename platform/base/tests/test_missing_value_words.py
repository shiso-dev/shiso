"""A value that is missing is asked for in the same words wherever the API refuses it: a choice left
empty says it is required, not that it "may not be null"."""

from typing import Any

from rest_framework import serializers

from base.accounts.api import exception_handler


class Line(serializers.Serializer[Any]):
    target = serializers.IntegerField()


class Form(serializers.Serializer[Any]):
    owner = serializers.IntegerField()
    lines = Line(many=True)
    note = serializers.CharField()
    kind = serializers.IntegerField(error_messages={"null": "Choose a kind."})


def test_an_empty_value_says_the_field_is_required_at_any_depth():
    form = Form(data={"owner": None, "lines": [{"target": None}], "note": "", "kind": None})
    assert not form.is_valid()
    response = exception_handler(serializers.ValidationError(form.errors), {})
    assert response is not None and response.data == {
        "owner": ["This field is required."],
        "lines": {0: {"target": ["This field is required."]}},
        "note": ["This field may not be blank."],
        "kind": ["Choose a kind."],  # a sentence of its own is kept
    }
