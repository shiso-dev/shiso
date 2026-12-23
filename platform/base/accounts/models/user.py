from django.contrib.auth.models import AbstractUser
from django.db import models

from base.tracking import Trackable


class User(Trackable, AbstractUser):
    # The break-glass administrator created by setup_admin; at most one (partial unique index).
    is_emergency_admin = models.BooleanField(default=False)
    # A service account is a User that only API tokens authenticate (no password login). It is
    # tied to the human who owns it; its effective scope never exceeds the owner's (authority.py).
    is_service_account = models.BooleanField(default=False)
    # Hidden from People and access, like an archived record: a former client user (0134).
    is_archived = models.BooleanField(default=False)
    # Raised to end every trusted browser at once (decision 0138); feeds the trust fingerprint.
    mfa_trust_epoch = models.PositiveIntegerField(default=0)
    service_account_owner = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="service_accounts"
    )

    # A data file may name a person (the system actor, decision 0170): matched by username.
    natural_key_fields = ("username",)

    status_look = {  # the words of the person's `status`
        "status": {
            "Active": ("success", "check"),
            "Inactive": ("neutral", "cross"),
            "Invited": ("warning", "clock"),
            "Not invited": ("neutral", "clock"),
        }
    }

    class Meta(AbstractUser.Meta):
        constraints = [
            models.CheckConstraint(
                name="service_account_has_owner",
                condition=models.Q(is_service_account=True, service_account_owner__isnull=False)
                | models.Q(is_service_account=False, service_account_owner__isnull=True),
            ),
            models.UniqueConstraint(
                fields=["is_emergency_admin"],
                condition=models.Q(is_emergency_admin=True),
                name="one_emergency_admin",
            ),
        ]
