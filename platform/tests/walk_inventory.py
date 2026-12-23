"""The surface inventory (U5r2a): every page, mode and dialog the app can show, generated from the
server declarations, so a new declaration cannot escape the walk's gates.

Sources: every ModelViews (list, card, workspace, form, and the form's create and edit modes),
every menu item and client action (`declared_routes`), the dialogs the browser opens, and the
server-rendered account pages. The walk records the outcome of each entry; an entry that is not
walked must say why (`not_walked`)."""

from dataclasses import dataclass
from typing import Any

from playwright.sync_api import Page

from base.view_engine.registry import declarations

from .test_u5b_e2e import declared_routes


@dataclass(frozen=True)
class Surface:
    name: str
    route: str
    mode: str  # view, create, edit, dialog or account

    @property
    def key(self) -> str:
        return f"{self.name}|{self.mode}"


DIALOGS = {
    "dialog:add-server": "/hosts?view=card",
    "dialog:adopt": "/discovery",
    "dialog:delete": "/environments/{env}?view=form",
}
ACCOUNT_PAGES = {
    "account:sign-in": "/accounts/login/",
    "account:mfa-code": "/accounts/2fa/authenticate/",
    "account:sign-out": "/accounts/logout/",
    "account:recovery-codes": "/accounts/2fa/recovery-codes/",
    "account:reauthenticate": "/accounts/reauthenticate/",
    "account:link-expired": "/setup/not-a-real-token",
}
# What the walk cannot reach, and why (listed in the evidence).
NOT_WALKED = {
    "dialog:auto-sign-out": "opens after the session timeout; the test cannot move that clock",
    "account:password-reset": "SHISO has no self-service reset (administrators issue links)",
    "account:invitation": "needs a live invitation token; only its expired-link page is walked",
    "account:two-step": "leads to Preferences once two-step is on; answers after a refused set-up",
}


def inventory(page: Page, live_server: Any) -> list[Surface]:
    surfaces: list[Surface] = []
    for name, route in declared_routes(page, live_server):
        surfaces.append(Surface(name, route, "view"))
    for declaration in declarations().values():
        surfaces.append(
            Surface(f"{declaration.model}:create", f"{declaration.route}/new", "create")
        )
        pk = page.request.get(live_server.url + declaration.endpoint).json()["results"][0]["id"]
        surfaces.append(
            Surface(f"{declaration.model}:edit", f"{declaration.route}/{pk}?view=form", "edit")
        )
    for name, route in DIALOGS.items():
        surfaces.append(Surface(name, route, "dialog"))
    for name, route in ACCOUNT_PAGES.items():
        surfaces.append(Surface(name, route, "account"))
    surfaces.append(Surface("design.Components", "/design/components", "view"))
    return list(dict.fromkeys(surfaces))
