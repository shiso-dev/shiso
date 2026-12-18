"""Driving the shared Select (decision 0130), which is a button and a listbox, not a native
<select>: `select_option` no longer applies."""

import re

from playwright.sync_api import Locator, Page


def select_button(scope: Page | Locator, label: str) -> Locator:
    """The trigger of the Select named `label` (its name is the shown value, then the label)."""
    # not the field's "Help: <label>" tooltip button
    return scope.get_by_role("button", name=re.compile(rf"^(?!Help: ).*(^|\s){re.escape(label)}$"))


def choose(scope: Page | Locator, label: str, option: str) -> None:
    """Open the Select named `label` and pick the option with exactly this text."""
    select_button(scope, label).click()
    page = scope if isinstance(scope, Page) else scope.page
    page.get_by_role("option", name=option, exact=True).click()
