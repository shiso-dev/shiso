"""The web process with the routes of the async process, as in development (SHISO_LIVE_IN_WEB)."""

from shiso import live_urls, urls

urlpatterns = [*live_urls.urlpatterns, *urls.urlpatterns]
