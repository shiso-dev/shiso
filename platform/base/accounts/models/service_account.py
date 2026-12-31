from typing import ClassVar

from django.contrib.auth.models import UserManager
from django.db import models

from base.accounts.models.user import User


class ServiceAccounts(UserManager["ServiceAccount"]):
    def get_queryset(self) -> models.QuerySet["ServiceAccount"]:
        return super().get_queryset().filter(is_service_account=True)


class ServiceAccount(User):
    """A service account, as its own model ID for the access rows; it has no table."""

    objects: ClassVar[ServiceAccounts] = ServiceAccounts()

    class Meta:
        proxy = True

    status_look = {"status": {"Owner inactive": ("neutral", "cross")}}  # beside the person's words
