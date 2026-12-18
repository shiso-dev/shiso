"""Helpers moved out of test_view_engine.py (MOD1 part 4b)."""

from typing import Any

from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate


def request_for(user: Any) -> Request:
    request = APIRequestFactory().get("/api/v1/views/tenancy.Environment")
    force_authenticate(request, user=user)
    return Request(request)
