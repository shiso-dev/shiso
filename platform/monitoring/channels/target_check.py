"""Where a webhook may connect (security review of M06-1, audit F49). https only, no credentials
in the URL, and every address the name resolves to must be public, unless the channel allows
private targets. The addresses are resolved ONCE here and the caller connects to one of those
same addresses, so a name that changes its answer between the check and the connection (DNS
rebinding) cannot reach a private address."""

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
# Prefixes that translate to, or are, IPv4 or local hosts, private ones included: refused whole.
# NAT64 and its local-use prefix; the deprecated IPv4-compatible `::a.b.c.d`; SIIT's translated
# `::ffff:0:a.b.c.d`; site-local fec0::/10 (deprecated, but a network may still route it); and the
# segment-routing block 5f00::/16.
NOT_PUBLIC = tuple(
    ipaddress.ip_network(net)
    for net in (
        "64:ff9b::/96", "64:ff9b:1::/48", "::/96", "::ffff:0:0:0/96", "fec0::/10", "5f00::/16",
    )
)  # fmt: skip


class TargetRefused(ValueError):
    pass


@dataclass(frozen=True)
class Target:
    host: str  # the name in the URL: the Host header and the certificate name
    port: int
    path: str  # with the query
    addresses: tuple[str, ...]  # every checked address, in the resolver's order


def _literal(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(
            int(host) if host.isdigit() else host
        )  # 2130706433 is 127.0.0.1
    except ValueError:
        return None


def _addresses(host: str, port: int) -> list[IPAddress]:
    if (literal := _literal(host)) is not None:
        return [literal]
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise TargetRefused(f"The name {host} cannot be resolved.") from exc
    return [ipaddress.ip_address(str(info[4][0])) for info in found]


def _is_public(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if any(address in net for net in NOT_PUBLIC if net.version == address.version):
        return False
    return address.is_global and not address.is_multicast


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
    addresses = _addresses(host, port)
    if not addresses:
        raise TargetRefused(f"The name {host} cannot be resolved.")
    if not allow_private and not all(_is_public(a) for a in addresses):
        raise TargetRefused("The address points into a private or local network.")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return Target(host, port, path, tuple(str(a) for a in addresses))
