"""Vite and collectstatic content hashes may both be cached for one year."""

import re
from wsgiref.headers import Headers

HASHED = re.compile(r"/web/assets/[^/]+-[A-Za-z0-9_-]{8,}\.[^/]+$|\.[0-9a-f]{12}\.")


def immutable(path: str, url: str) -> bool:
    return HASHED.search(url) is not None


def cache_headers(headers: Headers, path: str, url: str) -> None:
    if immutable(path, url):
        headers["Cache-Control"] = "public, max-age=31536000, immutable"
