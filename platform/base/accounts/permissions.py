"""Pure permission gates shared by real requests and presentation probes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from rest_framework.permissions import AllowAny as DRFAllowAny
from rest_framework.permissions import IsAuthenticated as DRFIsAuthenticated
from rest_framework.request import Request

if TYPE_CHECKING:
    from rest_framework.views import APIView


class IsAuthenticated(DRFIsAuthenticated):
    def allows(self, request: Request, view: APIView) -> bool:
        return super().has_permission(request, view)

    def has_permission(self, request: Request, view: APIView) -> bool:
        return self.allows(request, view)


class AllowAny(DRFAllowAny):
    def allows(self, request: Request, view: APIView) -> bool:
        return True

    def has_permission(self, request: Request, view: APIView) -> bool:
        return self.allows(request, view)
