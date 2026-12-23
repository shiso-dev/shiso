"""The routes of the async process (`shiso.asgi`, served on its own port behind the same proxy): the
requests an agent holds open. A held request must not occupy a sync web worker,
so these are never in `shiso.urls`; the proxy sends `/agent/v1/logs/` here.
The agent's namespace is the same: only the process that answers differs. A core module lists its
own in a `live_urls.py` at its root."""

from django.conf import settings

from base.shell_parts import live_url_patterns

urlpatterns = live_url_patterns(settings.SHISO_MODULES, settings.BASE_DIR)
