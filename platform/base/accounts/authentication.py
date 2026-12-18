"""DRF authentication for service accounts: `Authorization: Bearer shiso_<prefix>_<secret>`."""

import hmac
from datetime import timedelta

from django.utils import timezone
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.request import Request

from base.accounts.models import ApiToken, User, hash_token

LAST_USED_INTERVAL = timedelta(minutes=1)  # at most one last_used_at write per token per minute


class ApiTokenAuthentication(BaseAuthentication):
    def authenticate_header(self, request: Request) -> str | None:
        # DRF answers 401 (not 403) only when the first authenticator returns a header, and
        # AuthenticationFailed must be 401. Offer the challenge only to requests that sent a
        # bearer token, so anonymous and session requests keep their 403.
        return "Bearer" if self._parts(request) else None

    @staticmethod
    def _parts(request: Request) -> list[bytes]:
        parts = get_authorization_header(request).split()
        return parts if parts and parts[0].lower() == b"bearer" else []

    def authenticate(self, request: Request) -> tuple[User, ApiToken] | None:
        parts = self._parts(request)
        if not parts:
            return None  # not a token request: session authentication may still apply
        # One message for every failure, so the response says nothing about why.
        invalid = AuthenticationFailed("Invalid token.")
        if len(parts) != 2:
            raise invalid
        try:
            _, prefix, _ = parts[1].decode().split("_", 2)
        except (UnicodeDecodeError, ValueError):
            raise invalid from None
        token = (
            ApiToken.objects.select_related("service_account__service_account_owner")
            .filter(prefix=prefix)
            .first()
        )
        if token is None or not hmac.compare_digest(
            token.token_hash, hash_token(parts[1].decode())
        ):
            raise invalid
        sa = token.service_account
        now = timezone.now()
        owner = sa.service_account_owner
        if (
            token.revoked_at is not None
            or token.expires_at <= now
            or not sa.is_service_account
            or not sa.is_active
            or owner is None
            or not owner.is_active
        ):
            raise invalid
        if token.last_used_at is None or now - token.last_used_at >= LAST_USED_INTERVAL:
            ApiToken.objects.filter(pk=token.pk).update(last_used_at=now)
        return sa, token
