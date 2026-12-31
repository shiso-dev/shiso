import os
from importlib import import_module
from typing import Any

from django.conf import settings
from django.core.asgi import get_asgi_application

from base.http import MAX_BODY_BYTES
from shiso.middleware import too_large


def limit_body(app: Any, most: int) -> Any:
    """Django's async handler reads the whole body before it looks at the address, so the limit
    stands in front of it: 413 by Content-Length, and by counting what arrives."""

    async def refuse(path: str, send: Any) -> None:
        body, named = too_large(path)
        headers = [(name.lower().encode(), value.encode()) for name, value in named.items()]
        headers.append((b"content-length", b"%d" % len(body)))
        await send({"type": "http.response.start", "status": 413, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def limited(scope: Any, receive: Any, send: Any) -> Any:
        if scope["type"] != "http":
            return await app(scope, receive, send)
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > most:
            return await refuse(scope["path"], send)
        body, more = bytearray(), True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return None
            body += message.get("body", b"")
            if len(body) > most:
                return await refuse(scope["path"], send)
            more = message.get("more_body", False)
        read = [{"type": "http.request", "body": bytes(body), "more_body": False}]

        async def again() -> Any:
            return read.pop() if read else await receive()

        return await app(scope, again, send)

    return limited


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shiso.settings")
application = limit_body(get_asgi_application(), MAX_BODY_BYTES)
# Now, not with the first request: a wrong declaration in a module's `shell.py` or `controllers/`
# stops the process and names the module.
import_module(settings.ROOT_URLCONF)
