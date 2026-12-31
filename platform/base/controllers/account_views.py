from django.contrib.auth.forms import SetPasswordForm
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from base.accounts.models import AccountToken, hash_token
from base.accounts.password_checks import password_rules
from base.tracking import track

_AFTER_ACTIVATION = {"setup": "account-ready", "invite": "account-ready"}


@never_cache
@require_http_methods(["GET", "POST"])
def activate(request: HttpRequest, token: str, purpose: str) -> HttpResponse:
    """Set the password for a setup or invite link; each purpose only works at its own URL."""
    with transaction.atomic():
        # Row lock: a concurrent second submit waits, then finds used_at set and gets the 404.
        found = (
            AccountToken.objects.select_for_update(of=("self",))
            .select_related("user")
            .filter(token_hash=hash_token(token), purpose=purpose)
            .first()
        )
        if found is None or not found.is_valid():
            return render(request, "accounts/link_expired.html", status=404)
        form = SetPasswordForm(found.user, request.POST or None)
        form.fields["new_password1"].help_text = password_rules()
        if request.method == "POST" and form.is_valid():
            user = form.save(commit=False)
            user.is_active = True
            user.save()
            track(user, user)
            found.used_at = timezone.now()
            found.save(update_fields=["used_at"])
            return redirect(_AFTER_ACTIVATION[purpose])
    return render(request, "accounts/setup.html", {"form": form, "purpose": purpose})


@never_cache
def account_ready(request: HttpRequest) -> HttpResponse:
    return render(request, "accounts/account_ready.html")
