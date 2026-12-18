"""Helpers moved out of test_u5c3a.py (MOD1 part 4b)."""

from typing import Any

PREVIEW = "/api/v1/models/discovery.resource/actions/adoption-preview"


ADOPT = "/api/v1/models/discovery.resource/actions/adopt-many"


def post(api: Any, url: str, **body: Any):
    return api.post(url, body, format="json")
