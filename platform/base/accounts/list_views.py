"""APIView list adapter, separate from the classes imported while DRF settings load."""

from typing import Any

from rest_framework import mixins
from rest_framework.generics import GenericAPIView
from rest_framework.request import Request
from rest_framework.response import Response


class ListAPIView(mixins.ListModelMixin, GenericAPIView[Any]):
    """Reuse DRF's list path, serializers and pagination, including its schema."""

    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return self.list(request, *args, **kwargs)
