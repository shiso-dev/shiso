"""Which PostgreSQL server and which databases an Odoo service uses, and where that server stands.
No database.

An Odoo takes its host, port and database from its command line, its variables and its
configuration file; which one wins depends on its version and on the start script of the official
image. A container then finds the host by its own networks. Where two answers are possible, or
something was not read, the answer is "not known": a wrong one shows a client the log of another.

A place is a text: `h<host>` (this server itself), `h<host>/<project>/<service>` or
`h<host>/container:<name>` (one of its containers), `h<host>/<word>` (a name or private address as
this server means it), a public address (the same place from everywhere), and
`h<host>/in <service>/<word>` for a word only that service can explain.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_interface
from typing import Any

Address = IPv4Address | IPv6Address
Container = dict[str, Any]
HOST = re.compile(r"[a-z0-9_][a-z0-9_.-]{0,252}|/[A-Za-z0-9_./-]{0,250}", re.ASCII)
PORT = re.compile(r"[1-9][0-9]{0,4}", re.ASCII)
# the names Compose allows; a container made by hand can have any label
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*", re.ASCII)
ONE_NAME = re.compile(r"\^?([A-Za-z0-9_-]+)\$", re.ASCII)  # a dbfilter that fits one database
NAMELESS = frozenset({"bridge", "host", "none"})  # Docker's own networks: no name is found there
UNRESOLVED = "unresolved"
MORE = ", more databases"  # after a basis: the service can serve databases that no scan lists


def address_of(text: str) -> Address | None:
    try:
        address = ip_address(text)
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def word_of(identity: str) -> str:
    """The place in the identity of a PostgreSQL server, without the server it was found on."""
    place = identity.removeprefix("pg@").rpartition(":")[0]
    return re.sub(r"^h\d+/", "", place)


@dataclass(frozen=True)
class Said:
    """What a service says about its database. `known`: nobody has to guess. `more`: its filter
    lets it serve databases that no scan lists. `names`: the databases that count in place of the
    file's `db_name`."""

    host: str
    port: str
    names: list[str] | None = None
    known: bool = True
    more: bool = False


def _first(*values: Any) -> str:
    return next((str(v) for v in values if v and v != "False"), "")


def _answers(script: bool, command: Any, variable: Any, pg: Any, file: Any, usual: str) -> set[str]:
    """What Odoo 17 and 18 use, and what 19 and 20 use. The official start script (`script`) adds
    the variable at the end of the command, where it wins, unless the file has the option; from 19
    on it leaves that out when the PG variable is set, which Odoo then reads itself."""
    if script and file is None:
        return {_first(variable, pg, usual), _first(command, pg) if pg else _first(variable, usual)}
    return {_first(command, file, pg), _first(command, pg, file)}


def said(database: dict[str, Any], fields: dict[str, Any], *, known: bool) -> Said:
    """`database` is what the agent read beside the configuration file; empty: an older agent,
    which reads only the names of the options (`known`: none of them says something else)."""
    command, variables = database.get("command") or {}, database.get("variables") or {}
    script = database.get("script") is True
    hosts = _answers(script, command.get("db_host"),
                     _first(variables.get("HOST"), variables.get("DB_PORT_5432_TCP_ADDR")),
                     variables.get("PGHOST"), fields.get("db_host"), "db")  # fmt: skip
    ports = _answers(script, command.get("db_port"),
                     _first(variables.get("PORT"), variables.get("DB_PORT_5432_TCP_PORT")),
                     variables.get("PGPORT"), fields.get("db_port"), "5432")  # fmt: skip
    ports = {p or "5432" for p in ports}
    names = _answers(False, command.get("database"), None, variables.get("PGDATABASE"),
                     fields.get("db_name"), "")  # fmt: skip
    on_command, file = command.get("dbfilter"), fields.get("dbfilter")
    filters = {_first(on_command, file), _first(on_command, variables.get("ODOO_DBFILTER"), file)}
    one = [ONE_NAME.fullmatch(f) for f in filters if f]
    listed = [n.strip() for n in _first(command.get("database"), fields.get("db_name")).split(",")]
    listed += [m.group(1) for m in one if m]
    host, port = min(hosts), min(ports)
    return Said(
        host=host, port=port if PORT.fullmatch(port) else "5432",
        names=list(dict.fromkeys(filter(None, listed))),
        known=known and not database.get("unclear") and PORT.fullmatch(port) is not None
        and len(hosts) == len(ports) == len(names) == 1 and not any("://" in n for n in names),
        more=not all(one) or len(filters) > 1,
    )  # fmt: skip


def _names(endpoint: dict[str, Any]) -> set[str]:
    return {str(n).lower() for n in endpoint.get("names") or []}


def _addresses(endpoint: dict[str, Any]) -> list[Any]:
    out = []
    for text in endpoint.get("addresses") or []:
        try:
            out.append(ip_interface(text))
        except ValueError:
            continue
    return out


@dataclass
class Containers:
    """The containers of one server, stopped ones too. `whole`: none was left out of the list."""

    host: int
    items: list[Container] = field(default_factory=list)
    whole: bool = True

    def __post_init__(self) -> None:
        self.places = Counter(self.place(c) for c in self.items)

    def place(self, c: Container) -> str:
        labels = str(c.get("project") or ""), str(c.get("service") or "")
        if all(map(LABEL.fullmatch, labels)):
            return f"h{self.host}/{'/'.join(labels)}"
        return f"h{self.host}/container:{c.get('name')}"

    def _one(self, found: list[Container], asking: Container | None) -> Container | None:
        """The only one, if it is not the asking one itself and no other one has its labels."""
        ok = len(found) == 1 and found[0] is not asking and self.places[self.place(found[0])] == 1
        return found[0] if ok else None

    def named(self, asking: Container, word: str) -> Container | None:
        """The one container that answers to a name in the networks of the asking one."""
        own = {e["network"] for e in asking.get("endpoints") or []} - NAMELESS
        near = [c for c in self.items if own & set(c.get("networks") or [])]
        if not self.whole or not all("endpoints" in c for c in near):
            return None
        return self._one(
            [
                c for c in near
                if any(e["network"] in own and word in _names(e) for e in c["endpoints"])
            ],
            asking,
        )  # fmt: skip

    def addressed(self, asking: Container | None, address: Address) -> tuple[str, Container | None]:
        """("container", it), ("gateway", None): the server itself, ("", None): no container's, or
        (UNRESOLVED, None). A container reaches only what stands in its own networks."""
        seen = [c for c in self.items if "endpoints" in c]
        if not seen and (address.is_global or not any(map(_blind, self.items))):
            return "", None  # an older agent
        own = {e["network"] for e in (asking or {}).get("endpoints") or []}
        ends = [(c, e) for c in seen for e in c["endpoints"] if not asking or e["network"] in own]
        if any(str(address) in (e.get("gateways") or []) for _, e in ends):
            return "gateway", None
        having = [c for c, e in ends if any(address == a.ip for a in _addresses(e))]
        if having and self.whole and (one := self._one(having, asking)):
            return "container", one
        every = [a.network for c in seen for e in c["endpoints"] for a in _addresses(e)]
        blind = not self.whole or len(seen) < len(self.items)
        if having or any(address in net for net in every) or (blind and not address.is_global):
            return UNRESOLVED, None
        return "", None


def _only_there(host: int, service: str, word: str) -> tuple[str, str, None]:
    if len(word) > 100:
        word = sha256(word.encode(errors="replace")).hexdigest()
    return f"h{host}/in {service}/{word}", UNRESOLVED, None


def locate(
    containers: Containers, service: str, asking: Container | None, word: str
) -> tuple[str, str, Container | None]:
    """(place, basis, container) of the host that a service names. `asking` is its own container;
    None: a service of systemd, for which "localhost", a socket and a name mean this server's.
    "::1" is a place of its own: another PostgreSQL can listen there."""
    host, address = containers.host, address_of(word)
    if asking is None and word in ("", "localhost", "127.0.0.1"):
        return f"h{host}", "local", None
    if address is not None:
        own = address.is_loopback or address.is_unspecified or address.is_link_local
        if asking is not None and (own or (_blind(asking) and not address.is_global)):
            return _only_there(host, service, word)
        basis, found = containers.addressed(asking, address)
        if found is not None:
            return containers.place(found), basis, found
        if basis == "gateway":  # not "localhost": another PostgreSQL can listen there
            return f"h{host}/{address}", basis, None
        if basis == UNRESOLVED:
            return _only_there(host, service, word)
        return (str(address) if address.is_global else f"h{host}/{address}"), "literal", None
    word = word.lower() if not word.startswith("/") else word
    if not HOST.fullmatch(word):
        return _only_there(host, service, word)
    if asking is None:
        taken = any(c.get("service") == word and "odoo" not in c for c in containers.items)
        return _only_there(host, service, word) if taken else (f"h{host}/{word}", "literal", None)
    own_names = {str(n).lower() for n in _database(asking).get("own_names") or []}
    if word not in own_names and (found := containers.named(asking, word)):
        return containers.place(found), "container", found
    return _only_there(host, service, word)


def _default_gateway(asking: Container | None, word: str) -> bool:
    """This server's own end of Docker's network `bridge`. In a network that somebody made, the
    gateway can be another machine (macvlan)."""
    return any(
        e["network"] == "bridge" and word in (e.get("gateways") or [])
        for e in (asking or {}).get("endpoints") or []
    )


def place_name(
    place: str, basis: str, service: str, asking: Container | None = None, host: str = ""
) -> str:
    """The word or address in a place that may lead to the same server from another one; "": it
    cannot, or that is known. A path is this server's own. `asking`: the container of the service;
    `host`: as it names it, for the place of a long name holds only its hash."""
    if basis not in ("literal", "gateway", UNRESOLVED):
        return ""
    word = re.sub(r"^h\d+/", "", place).removeprefix(f"in {service}/")
    address = address_of(word)
    if word in ("", "localhost") or (address and (address.is_loopback or address.is_unspecified)):
        return ""
    if basis == "gateway" and _default_gateway(asking, word):
        return ""
    if word.startswith("/"):
        return f"{place.partition('/')[0]}{word}"
    plain = host.lower()
    return plain if len(plain) > 100 and HOST.fullmatch(plain) else word


def _blind(c: Container) -> bool:
    """An agent of today that could not say how the container stands in its networks."""
    today = "postgres" in c or "database" in (c.get("command") or {})
    return today and "endpoints" not in c


def _database(c: Container) -> dict[str, Any]:
    return (c.get("command") or {}).get("database") or {}
