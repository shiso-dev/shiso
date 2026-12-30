"""Which machine a name leads to, and whether it is a public one. Whoever connects to an address a
person typed (a webhook, a Git host) asks here ONCE and connects to one of these same addresses, so
a name that changes its answer in between cannot lead somewhere else."""

import ipaddress
import socket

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


class UnknownName(ValueError):
    pass


def _literal(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(
            int(host) if host.isdigit() else host
        )  # 2130706433 is 127.0.0.1
    except ValueError:
        return None


def addresses_of(host: str, port: int) -> list[IPAddress]:
    """Every address the name has now, never an empty list."""
    if (literal := _literal(host)) is not None:
        return [literal]
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:  # UnicodeError: a part over 63 letters, or empty
        raise UnknownName(f"The name {host} cannot be resolved.") from exc
    if not found:
        raise UnknownName(f"The name {host} cannot be resolved.")
    return [ipaddress.ip_address(str(info[4][0])) for info in found]


def is_public(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if any(address in net for net in NOT_PUBLIC if net.version == address.version):
        return False
    return address.is_global and not address.is_multicast


# "This network": 0.0.0.0/8 reaches the own machine on Linux.
THIS_NETWORK = ipaddress.ip_network("0.0.0.0/8")


def is_own_machine(address: IPAddress) -> bool:
    """SHISO's own machine or network link, or an address that hides another one: refused whoever
    allows private addresses."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return (
        address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_multicast
        or address.is_reserved
        or any(
            address in net for net in (*NOT_PUBLIC, THIS_NETWORK) if net.version == address.version
        )
    )
