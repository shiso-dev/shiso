from allauth.account import urls as allauth_account_urls
from django.conf import settings
from django.urls import include, path, re_path

import base.accounts.people_api  # noqa: F401  (each registers its generic routes on import)
import base.view_engine.saved_filters  # noqa: F401
from base.accounts.live_settings import registering_urls
from base.shell_parts import live_url_patterns
from base.view_engine import shell as views
from base.view_engine.api import ViewsView
from base.view_engine.csv_export import CsvExportView
from base.view_engine.model_api import generic_routes
from base.view_engine.preferences import ColumnPreferencesView
from shiso import attention, health, navigation, search, server_errors
from shiso.client_actions import ClientActionView
from shiso.controllers import build_patterns
from shiso.interface_preferences import (
    InterfacePreferencesView,
    NavigationEntriesView,
    NavigationEntryView,
)

# Recovery is `reset_sign_in` and a person's sessions are listed by our API, so allauth's emailed
# password-reset pages and its sessions page are not mounted: one way each (decision 0162). Nor are
# its email pages: an administrator changes a person's address (owner, 23 Dec). Nor the pages that
# mail a code to confirm who one is: that method is off (settings).
with registering_urls():  # imports allauth's mfa URLs (the trust route)
    allauth_urls = [
        *(
            p
            for p in allauth_account_urls.urlpatterns
            if not any(
                word in (getattr(p, "name", None) or "")
                for word in ("reset", "email", "reauthentication_code")
            )
        ),
        path("2fa/", include("allauth.mfa.urls")),
    ]

urlpatterns = [
    *generic_routes(),
    path("api/v1/client-actions/<str:tag>", ClientActionView.as_view(), name="api-client-action"),
    path(
        "api/v1/interface-preferences",
        InterfacePreferencesView.as_view(),
        name="api-interface-preferences",
    ),
    path(
        "api/v1/navigation-entries", NavigationEntriesView.as_view(), name="api-navigation-entries"
    ),
    path(
        "api/v1/navigation-entries/<int:pk>",
        NavigationEntryView.as_view(),
        name="api-navigation-entry",
    ),
    path(
        "api/v1/errors/<str:error_id>/", server_errors.ServerErrorView.as_view(), name="api-error"
    ),
    path("healthz", health.healthz),
    path("readyz", health.readyz),
    path("api/v1/search", search.SearchView.as_view(), name="api-search"),
    path("api/v1/attention", attention.AttentionView.as_view(), name="api-attention"),
    path("api/v1/navigation", navigation.NavigationView.as_view(), name="api-navigation"),
    path("api/v1/views/<str:model>", ViewsView.as_view(), name="api-views"),
    path("api/v1/exports/<str:model>", CsvExportView.as_view(), name="api-export"),
    path(
        "api/v1/view-preferences/<str:model>",
        ColumnPreferencesView.as_view(),
        name="api-view-preferences",
    ),
    # Every module's controllers, before allauth: sign-in and the trust step take its paths.
    *build_patterns(settings.SHISO_MODULES, settings.BASE_DIR),
    path("accounts/", include(allauth_urls)),
    path("design/components", views.design_components, name="design-components"),
    path("settings", views.settings_shell, name="settings"),
    path("access", views.settings_shell, name="settings-access"),
    re_path(
        r"^(?!(?:api/|agent/|accounts/|static/|setup/|invite/|account-ready|healthz|readyz)).*$",
        views.shell,
        name="shell",
    ),
]

handler500 = "shiso.server_errors.server_error"  # records every 500 (decision 0132)

if settings.SHISO_LIVE_IN_WEB:
    urlpatterns = [*live_url_patterns(settings.SHISO_MODULES, settings.BASE_DIR), *urlpatterns]
