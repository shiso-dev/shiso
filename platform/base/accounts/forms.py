from typing import Any

from allauth.account.forms import LoginForm as AllauthLoginForm
from allauth.account.forms import ReauthenticateForm as AllauthReauthenticateForm
from allauth.core import context
from allauth.mfa import app_settings as mfa_app_settings
from allauth.mfa.base.forms import AuthenticateForm as AllauthAuthenticateForm
from allauth.mfa.base.forms import ReauthenticateForm as AllauthCodeForm
from allauth.mfa.totp.forms import ActivateTOTPForm as AllauthActivateTOTPForm
from django import forms

from base.accounts import trusted_browsers


class _LabelOnly:
    """The label names a field: no placeholder says it a second time."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for field in self.fields.values():  # type: ignore[attr-defined]
            field.widget.attrs.pop("placeholder", None)


class LoginForm(_LabelOnly, AllauthLoginForm):  # type: ignore[misc]
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["password"].help_text = ""


class ReauthenticateForm(_LabelOnly, AllauthReauthenticateForm):  # type: ignore[misc]
    pass


class CodeReauthenticateForm(_LabelOnly, AllauthCodeForm):  # type: ignore[misc]
    pass


class ActivateTOTPForm(_LabelOnly, AllauthActivateTOTPForm):  # type: ignore[misc]
    pass


class AuthenticateForm(_LabelOnly, AllauthAuthenticateForm):  # type: ignore[misc]
    """The code step, with the choice to trust this browser (decision 0138)."""

    trust = forms.BooleanField(required=False, label="Trust this browser")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not mfa_app_settings.TRUST_ENABLED:  # a box that does nothing is not offered
            del self.fields["trust"]
            return
        days = trusted_browsers.lifetime_days()
        self.fields[
            "trust"
        ].help_text = (
            f"Next time you sign in on this browser, only your password is asked, for {days} days."
        )

    def save(self) -> None:
        super().save()
        context.request.session[trusted_browsers.CHOICE_KEY] = self.cleaned_data.get("trust", False)
