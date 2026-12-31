import logging
from typing import Any

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.internal.flows.login import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.mfa.internal.flows import trust
from allauth.mfa.models import Authenticator
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse

from base.accounts import services
from base.accounts.models import User
from base.vault.crypto import cipher

logger = logging.getLogger(__name__)


class AccountAdapter(DefaultAccountAdapter):  # type: ignore[misc]
    def is_open_for_signup(self, request: HttpRequest) -> bool:
        """Accounts come only from setup and invitation tokens, never from public sign-up."""
        return False

    @transaction.atomic
    def login(self, request: HttpRequest, user: User) -> None:
        """allauth decided about the code step before this. If an app was set up since then
        (SetUpTwoStepView takes the same lock), the sign-in starts again and asks for the code."""
        User.objects.select_for_update(no_key=True).get(pk=user.pk)
        methods = request.session.get(AUTHENTICATION_METHODS_SESSION_KEY, [])
        asked = [method.get("id") for method in methods if method["method"] == "mfa"]
        if (
            services.has_totp(user)
            and not Authenticator.objects.filter(user=user, pk__in=asked).exists()
            and not trust.is_trusted_browser(request, user)
        ):
            raise ImmediateHttpResponse(HttpResponseRedirect(reverse("account_login")))
        super().login(request, user)
        request.session.save()  # committed under the lock, so a set-up that waits can end it

    def get_client_ip(self, request: HttpRequest) -> str:
        """allauth raises ImproperlyConfigured when X-Forwarded-For has fewer addresses than the
        proxy count. A signed-in person keeps working with the proxy's address; a sign-in gets 400,
        or a stranger's own header could count as the address."""
        try:
            return str(super().get_client_ip(request))
        except ImproperlyConfigured:
            if request.user.is_authenticated:  # on every request, so without a log line
                return str(request.META.get("REMOTE_ADDR", ""))
            logger.error(
                "SHISO_TRUSTED_PROXY_COUNT is higher than the number of addresses in "
                "X-Forwarded-For: set it to the number of proxies in front of SHISO"
            )
            words = "SHISO cannot take sign-ins: tell your administrator."
            answer = HttpResponse(words, status=400, content_type="text/plain; charset=utf-8")
            raise ImmediateHttpResponse(answer) from None

    def authenticate(self, request: HttpRequest, **credentials: Any) -> Any:
        """Service accounts authenticate with API tokens only, never a password."""
        user = super().authenticate(request, **credentials)
        return None if getattr(user, "is_service_account", False) else user

    def _get_login_attempts_cache_key(self, request: HttpRequest, **credentials: Any) -> str:
        """Wrong passwords are counted for each username, whatever address of SHISO was used.
        A private method of allauth: a test fails when a new version no longer calls it."""
        return f"username:{credentials['username'].lower()}"

    def add_message(
        self,
        request: HttpRequest,
        level: int,
        message_template: str | None = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        # Turning two-step off ends on Preferences, which shows no Django messages: allauth's
        # would turn up later on some other page.
        if message_template != "mfa/messages/totp_deactivated.txt":
            super().add_message(request, level, message_template, *args, **kwargs)


class MFAAdapter(DefaultMFAAdapter):  # type: ignore[misc]
    """Encrypts TOTP secrets at rest (allauth stores them in the clear by default).

    The key is separate from SECRET_KEY so rotating Django's key does not break every TOTP.
    """

    def encrypt(self, text: str) -> str:
        return cipher("mfa").encrypt(text.encode()).decode()

    def decrypt(self, encrypted_text: str) -> str:
        return cipher("mfa").decrypt(encrypted_text.encode()).decode()

    def can_delete_authenticator(self, authenticator: Authenticator) -> bool:
        """A person whose role requires two-step sign-in cannot turn it off (the setting is read
        now). An administrator's reset of someone's sign-in does not come through here."""
        return not services.mfa_required_for(authenticator.user)
