from typing import Any

from rest_framework import serializers

from base.accounts.action_serializers import ActionSerializer, actions
from base.view_engine.model_api import ModelAPI, model_viewset
from tests.sample_extension.models import Notebook


class EntrySerializer(serializers.Serializer[Any]):
    name = serializers.CharField(max_length=80)
    quantity = serializers.IntegerField(min_value=1)


class NotebookSerializer(ActionSerializer[Notebook]):
    lines = EntrySerializer(many=True, required=False, default=list)

    class Meta:
        model = Notebook
        fields = ["id", "name", "lines", "actions"]
        read_only_fields = ["id"]

    def get_actions(self, obj: Notebook) -> dict[str, dict[str, Any]]:
        return actions(
            edit=NOTEBOOK_API.edit(self.authority, obj),
            delete=NOTEBOOK_API.delete(self.authority, obj),
        )


NOTEBOOK_API = ModelAPI(
    model="sample_extension.Notebook",
    list_serializer=NotebookSerializer,
    detail_serializer=NotebookSerializer,
    ordering_fields=("id", "name"),
    search_fields=("name",),
)
NotebookViewSet = model_viewset(NOTEBOOK_API)
