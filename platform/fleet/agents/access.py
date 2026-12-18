"""Who may add servers: whoever the access rows of `agents.Host` give `create` (administrators, and
any role or person an administrator raised `add_servers` on, decision 0117); a service account
never may. The one place the answer is asked outside the generic API: the services and the
serializer's action flags."""

from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.view_engine import access


def may_add_servers(user: User) -> bool:
    if not user.is_authenticated or user.is_service_account:
        return False
    if (cached := getattr(user, "_may_add_servers", None)) is None:
        ctx = AuthorityContext.for_user(user)
        cached = access.load().refusal("agents.Host", "create", ctx) is None
        user._may_add_servers = cached  # type: ignore[attr-defined]  # one answer per request
    return bool(cached)
