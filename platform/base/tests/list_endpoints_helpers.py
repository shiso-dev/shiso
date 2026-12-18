"""Helpers moved out of test_list_endpoints.py (MOD1 part 4b)."""

from typing import Any
from urllib.parse import parse_qsl

from rest_framework.test import APIClient

from .model_urls import model_url


def endpoint(case: str, w: Any) -> str:
    suffix = (
        f"models/accounts.apitoken/?service_account={w.a.sa['id']}" if case == "tokens" else case
    )
    return model_url(suffix)


def rows(api: APIClient, url: str, params: Any = None) -> Any:
    url, _, query = url.partition("?")  # the client would replace a query string by `params`
    response = api.get(url, {**dict(parse_qsl(query)), **(params or {})})
    assert response.status_code == 200, response.content
    data = response.json()
    assert set(data) == {"count", "next", "previous", "results"}
    return data
