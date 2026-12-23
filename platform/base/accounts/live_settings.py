"""Values that allauth and Django read at import time, read from the settings store instead
(decision 0174, point 5): each adapter asks at the moment of use, so a change applies without a
restart. Nothing else in the code base reads these values."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

from allauth.account import app_settings as account_settings
from allauth.mfa import app_settings as mfa_settings
from django.contrib.auth.password_validation import MinimumLengthValidator
from django.db import DatabaseError

from base.accounts import trusted_browsers
from base.configuration.values import UnknownSetting, settings_value


class SettingsMinimumLengthValidator(MinimumLengthValidator):
    """Django's length validator, with the length taken from base.password_min_length."""

    def __init__(self) -> None:  # the length is not an option of this validator
        pass

    @property
    def min_length(self) -> int:  # type: ignore[override]
        return int(settings_value("base.password_min_length"))


class StoreMFASettings(mfa_settings.AppSettings):  # type: ignore[misc]
    """The trusted-browser switch and period (the cookie's age is the period)."""

    registering_urls = False

    @property
    def _TRUST_STAGE_ENABLED(self) -> bool:  # noqa: N802 (allauth's own name)
        """allauth adds the trust route once, while its URLs load. The switch is live, so the route
        must exist whatever it holds then: the stage and the view still ask the switch."""
        return True if self.registering_urls else super()._TRUST_STAGE_ENABLED

    def _setting(self, name: str, dflt: Any) -> Any:
        if name == "TRUST_ENABLED":
            # allauth reads this while the URLs load, before a new database has its settings
            # (migrate, makemigrations, the no-database start-up checks): the switch fails safe
            # (off) until the store can answer.
            try:
                return bool(settings_value("base.mfa_trust_enabled"))
            except (
                DatabaseError,
                UnknownSetting,
                RuntimeError,
            ):  # RuntimeError: database forbidden
                return False
        if name == "TRUST_COOKIE_AGE":
            return timedelta(days=trusted_browsers.lifetime_days())
        return super()._setting(name, dflt)


class StoreAccountSettings(account_settings.AppSettings):  # type: ignore[misc]
    """How many failed sign-ins in how long: allauth builds its `login_failed` rate from these."""

    def _setting(self, name: str, dflt: Any) -> Any:
        if name == "LOGIN_ATTEMPTS_LIMIT":
            return settings_value("base.login_failed_attempts")
        if name == "LOGIN_ATTEMPTS_TIMEOUT":
            return settings_value("base.login_failed_window_seconds")
        return super()._setting(name, dflt)


def install() -> None:
    """Called once from `AccountsConfig.ready`: allauth's modules forward every lookup to the
    module-level instance, so replacing it changes what all of allauth sees."""
    mfa_settings._app_settings = StoreMFASettings("MFA_")
    account_settings._app_settings = StoreAccountSettings("ACCOUNT_")


@contextmanager
def registering_urls() -> Iterator[None]:
    """Wrap the import of allauth's URLs (`shiso/urls.py`): the trust route is added whatever the
    switch holds at that moment."""
    mfa_settings._app_settings.registering_urls = True
    try:
        yield
    finally:
        mfa_settings._app_settings.registering_urls = False
