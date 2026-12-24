"""Where a webhook may connect (security review of M06-1, audit F49). https only, no credentials
in the URL, and every address the name resolves to must be public, unless the channel allows
private targets. The addresses are resolved ONCE here and the caller connects to one of those
same addresses, so a name that changes its answer between the check and the connection (DNS
rebinding) cannot reach a private address."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from base.addresses import UnknownName, addresses_of, is_public


class TargetRefused(ValueError):
    pass


@dataclass(frozen=True)
class Target:
    host: str  # the name in the URL: the Host header and the certificate name
    port: int
    path: str  # with the query
    addresses: tuple[str, ...]  # every checked address, in the resolver's order


def check_target(url: str, *, allow_private: bool = False) -> Target:
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise TargetRefused("Use an https address.")
    if parts.username or parts.password:
        raise TargetRefused("Put no user name or password in the address.")
    host = (parts.hostname or "").strip(".")
    if not host:
        raise TargetRefused("The address has no host name.")
    try:
        port = parts.port or 443
    except ValueError as exc:  # not a number, or above 65535
        raise TargetRefused("The port in the address is not valid.") from exc
    try:
        addresses = addresses_of(host, port)
    except UnknownName as exc:
        raise TargetRefused(str(exc)) from exc
    if not allow_private and not all(is_public(a) for a in addresses):
        raise TargetRefused("The address points into a private or local network.")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return Target(host, port, path, tuple(str(a) for a in addresses))
