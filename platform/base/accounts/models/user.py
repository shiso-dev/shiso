from django.contrib.auth.models import AbstractUser
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from base.tracking import Trackable


class User(Trackable, AbstractUser):
    # Django's own field; only the sentence of a taken name differs: the app says "person".
    username = models.CharField(
        _("username"),
        max_length=150,
        unique=True,
        help_text=_("Required. 150 characters or fewer. Letters, digits and @/./+/-/_ only."),
        validators=[UnicodeUsernameValidator()],
        error_messages={"unique": _("A person with this username already exists.")},
    )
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

    @property
    def account_status(self) -> str:
        """Why a service account does nothing, or "Active": the words of its list and tokens."""
        if not self.is_active:
            return "Account inactive"
        owner = self.service_account_owner
        return "Active" if owner is not None and owner.is_active else "Owner inactive"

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
