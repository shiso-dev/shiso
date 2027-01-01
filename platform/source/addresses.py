"""Where a repository may be. Stricter than an alert webhook's address: SSH and HTTPS only, and
never SHISO's own machine or network link, whoever allows it, because the Git service connects from
inside SHISO."""

import ipaddress
import re
import threading
from urllib.parse import unquote

from base.addresses import NOT_PUBLIC, IPAddress, UnknownName, addresses_of, is_public
from base.deadline import Tether, run_within
from source.git_service.rules import Address, Refused, read_address

OTHER_FORM = (
    "Use git@host:path for a private repository or https://host/path for a public one, without a "
    "password."
)
OWN_MACHINE = "This address leads to SHISO's own machine or network link."
PRIVATE = (
    "This address leads into a private network. An administrator can tick 'Private address "
    "allowed'."
)
OWNER_AND_NAME = ("github.com", "bitbucket.org")  # where nothing stands below a repository
# "This network": 0.0.0.0/8 reaches the own machine on Linux.
THIS_NETWORK = ipaddress.ip_network("0.0.0.0/8")
LOOKUP_SECONDS = 5  # a person waits, and so does a thread of the web process
LONGEST_PATH = 500  # what `Repository.path` holds
BROKEN_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
STILL_LOOKING_UP = "SHISO is still looking up your last address. Try again in a moment."
# Who waits for a lookup, in this process: one person holds one of its threads at most.
_looking: set[int] = set()
_looking_lock = threading.Lock()


class AddressRefused(ValueError):
    """The text is for a person."""


def parse(text: str) -> Address:
    try:
        address = read_address(text)
        if not address.host.rpartition(".")[2][0].isalpha():
            ipaddress.IPv4Address(address.host)  # not 127.1 or 0x7f000001
        if BROKEN_ESCAPE.search(address.url):  # the server leaves such a path as it is
            raise ValueError
        path = place(address)[1]
        if not path or len(path) > LONGEST_PATH or not path.isprintable():  # %00 is a zero byte
            raise ValueError
    except (Refused, ValueError):
        raise AddressRefused(OTHER_FORM) from None
    return address


def not_a_page(address: Address) -> None:
    """Refuse what a browser shows for a page of a repository, such as one of its branches, with the
    addresses to use. GitLab keeps `/-/` for its own pages."""
    if address.ssh:
        return
    host, path = place(address)
    name = path.partition("/-/")[0]
    if host in OWNER_AND_NAME:
        name = "/".join(name.split("/")[:2])
    if name != path:
        name = name.removesuffix(".git")
        port = "" if address.port == 443 else f":{address.port}"
        raise AddressRefused(
            f"This is a page of the repository. Use https://{host}{port}/{name}, or "
            f"git@{host}:{name} if it is private."
        )


def place(address: Address) -> tuple[str, str]:
    """Host and path, the same for every spelling of one repository."""
    if address.url.startswith(("https://", "ssh://")):
        path = address.url.split("/", 3)[3]
    else:  # git@host:path, where "://" is part of the path
        path = address.url.partition(":")[2]
    path = re.sub(r"/+", "/", unquote(path, errors="strict")).strip("/")
    return address.host, path.removesuffix(".git")


def _never(address: IPAddress) -> bool:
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


def _done(person: int | None) -> None:
    if person is not None:
        with _looking_lock:
            _looking.discard(person)


def _lookup(address: Address, person: int | None) -> list[IPAddress]:
    try:
        return addresses_of(address.host, address.port)
    finally:  # here, so a lookup that was given up counts until it has ended
        _done(person)


def ip_of(address: Address, *, allow_internal: bool, person: int | None = None) -> str:
    """The one IP address to connect to, looked up now. All of the name's must be allowed.
    `person` is who waits for the answer in the web, and gets one lookup at a time."""
    if person is not None:
        with _looking_lock:
            if person in _looking:
                raise AddressRefused(STILL_LOOKING_UP)
            _looking.add(person)
    try:
        found = run_within(LOOKUP_SECONDS, Tether(), lambda: _lookup(address, person))
    except RuntimeError:  # no thread could be started, so no lookup ends the wait
        _done(person)
        raise
    except UnknownName as error:
        raise AddressRefused(str(error)) from error
    except TimeoutError:
        raise AddressRefused(f"Looking up {address.host} took too long. Try again.") from None
    if any(_never(one) for one in found):
        raise AddressRefused(OWN_MACHINE)
    if not allow_internal and not all(is_public(one) for one in found):
        raise AddressRefused(PRIVATE)
    return str(found[0])
