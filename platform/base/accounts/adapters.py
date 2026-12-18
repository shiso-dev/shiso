from typing import Any

from allauth.account.adapter import DefaultAccountAdapter
from allauth.mfa.adapter import DefaultMFAAdapter
from cryptography.fernet import Fernet
from django.conf import settings
from django.http import HttpRequest


class AccountAdapter(DefaultAccountAdapter):  # type: ignore[misc]
    def is_open_for_signup(self, request: HttpRequest) -> bool:
        """Accounts come only from setup and invitation tokens, never from public sign-up."""
        return False

    def authenticate(self, request: HttpRequest, **credentials: Any) -> Any:
        """Service accounts authenticate with API tokens only, never a password."""
        user = super().authenticate(request, **credentials)
        return None if getattr(user, "is_service_account", False) else user


class MFAAdapter(DefaultMFAAdapter):  # type: ignore[misc]
    """Encrypts TOTP secrets at rest (allauth stores them in the clear by default).

    The key is separate from SECRET_KEY so rotating Django's key does not break every TOTP.
    """

    def encrypt(self, text: str) -> str:
        return Fernet(settings.SHISO_MFA_ENCRYPTION_KEY).encrypt(text.encode()).decode()

    def decrypt(self, encrypted_text: str) -> str:
        return Fernet(settings.SHISO_MFA_ENCRYPTION_KEY).decrypt(encrypted_text.encode()).decode()
