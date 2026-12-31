from typing import Any

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "base.accounts"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from allauth.mfa.internal.flows import trust
        from django.utils.crypto import salted_hmac

        from base.accounts import (  # noqa: F401  (connect receivers; register the model APIs)
            address_notice,
            live_settings,
            people_api,
            permission_files,
            permission_keys,
            services,
            session_timeout,
            signals,
            trusted_browsers,
        )
        from base.configuration import services as configuration
        from base.mail_server import queue

        queue.register(address_notice.SOURCE, address_notice.compose, address_notice.settled)
        permission_files.require(*(v for k, v in vars(permission_keys).items() if k.isupper()))
        live_settings.install()
        configuration.register_check("base.mfa_required_roles", services.check_mfa_required_roles)
        configuration.register_overruled("base.api_token_default_days", "base.api_token_max_days")
        allauth_fingerprint = trust.create_config_fingerprint

        def fingerprint(user: Any) -> str:
            """allauth's fingerprint already changes with the password and authenticators; the
            epoch adds "forget trusted browsers" and deactivation."""
            base = allauth_fingerprint(user)
            return str(salted_hmac("shiso.mfa.trust", f"{base}|{user.mfa_trust_epoch}").hexdigest())

        trust.create_config_fingerprint = fingerprint

        allauth_is_trusted = trust.is_trusted_browser

        def is_trusted_browser(request: Any, user: Any) -> bool:
            """allauth's trust must pass and this browser's own token must match a live record
            of this person (U6g2); that is what lets one browser be forgotten alone."""
            return bool(allauth_is_trusted(request, user)) and trusted_browsers.accept(
                request, user
            )

        trust.is_trusted_browser = is_trusted_browser
