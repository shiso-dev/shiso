"""Where a repository may be: which addresses SHISO takes and which machine it connects to."""

import socket
import threading
import time
from typing import Any

import pytest

from source import addresses
from source.addresses import AddressRefused, ip_of, not_a_page, parse, place

HOST = "git.example.com"


def resolver(monkeypatch: pytest.MonkeyPatch, *answers: list[str]) -> list[str]:
    """Each lookup of HOST gives the next of `answers`; the last one stays."""
    asked: list[str] = []

    def fake(host: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        asked.append(host)
        found = answers[min(len(asked), len(answers)) - 1]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in found]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return asked


@pytest.mark.parametrize(
    "address",
    [
        "file:///srv/git/x.git",
        "/srv/git/x.git",
        "../x.git",
        "git://git.example.com/x.git",
        "ext::sh -c true",
        "http://git.example.com/x.git",
        "-oProxyCommand=true",
        "--upload-pack=true",
        "https://ann:password@git.example.com/x.git",
        "https://ann@git.example.com/x.git",
        "ssh://git:password@git.example.com/x.git",
        "ssh://-oProxyCommand=true/x.git",
        "git@-host:x.git",
        "https://git.example.com/x.git\nhttps://other.example.com/x.git",
        "https://git.example.com/x.git?token=secret",
        "https://0x7f000001/x.git",
        "https://127.1/x.git",
        "https://git.example.com/acme/%00x.git",
        "git@git.example.com:acme/x%0Ay.git",
        "https://git.example.com/" + "a" * 501,
        "git@git.example.com:" + "a" * 501,
        "",
        "   ",
        "git@git.example.com:/",
        "https://git.example.com/.git",
        "https://git.example.com/acme/w%65b%zz",
        "git@git.example.com:acme/%FF",
    ],
)
def test_an_address_of_another_form_is_refused(address: str) -> None:
    with pytest.raises(AddressRefused):
        parse(address)


@pytest.mark.parametrize(
    ("page", "https", "ssh"),
    [
        ("github.com/acme/x/tree/19.0", "github.com/acme/x", "github.com:acme/x"),
        ("github.com/acme/x.git/tree/19.0", "github.com/acme/x", "github.com:acme/x"),
        ("GitHub.com/acme/x/blob/19.0/a/b.py", "github.com/acme/x", "github.com:acme/x"),
        ("bitbucket.org/acme/x/src/main/", "bitbucket.org/acme/x", "bitbucket.org:acme/x"),
        ("git.example.com/a/b/x/-/tree/19.0", "git.example.com/a/b/x", "git.example.com:a/b/x"),
        ("git.example.com:8443/a/x/-/tree/1", "git.example.com:8443/a/x", "git.example.com:a/x"),
    ],
)
def test_a_page_of_the_git_host_is_refused_with_the_addresses_to_use(
    page: str, https: str, ssh: str
) -> None:
    with pytest.raises(AddressRefused) as refused:
        not_a_page(parse(f"https://{page}"))
    assert f"https://{https}, or git@{ssh} " in str(refused.value)


@pytest.mark.parametrize(
    "address",
    [
        "https://github.com/acme/x",
        "https://github.com/acme/x.git",
        "https://github.com/acme/x/",
        "https://git.example.com/a/b/c/tree/x",  # groups in groups, and one is called tree
        "git@git.example.com:acme/x/-/y.git",
    ],
)
def test_the_address_of_a_repository_is_not_taken_for_a_page(address: str) -> None:
    not_a_page(parse(address))


@pytest.mark.parametrize(
    "address",
    [
        "git@Git.example.com:acme/x.git",
        "git@git.example.com:/acme/x",
        "ssh://git@git.example.com/acme/x.git/",
        "ssh://git@git.example.com:22/acme/x",
        "https://git.example.com/acme/x.git",
        "https://git.example.com:443/acme/x/",
        "https://git.example.com/acme//x",
        "https://git.example.com/acme/%78.git",
    ],
)
def test_every_spelling_of_one_repository_has_one_place(address: str) -> None:
    assert place(parse(address)) == (HOST, "acme/x")


def test_the_longest_path_is_taken() -> None:
    assert place(parse("git@git.example.com:" + "a" * 500)) == (HOST, "a" * 500)


def test_two_repositories_have_two_places() -> None:
    assert place(parse("git@git.example.com:acme/x")) != place(parse("git@git.example.com:acme/y"))


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1", "127.8.8.8", "::1", "0.0.0.0", "::", "0.1.2.3", "169.254.169.254", "fe80::1",
        "::ffff:127.0.0.1", "::ffff:169.254.169.254", "224.0.0.1", "ff02::1", "240.0.0.1",
        "255.255.255.255", "64:ff9b::7f00:1", "::7f00:1",
    ],
)  # fmt: skip
@pytest.mark.parametrize("allow_internal", [False, True])
def test_shiso_itself_is_never_reached(
    monkeypatch: pytest.MonkeyPatch, ip: str, allow_internal: bool
) -> None:
    resolver(monkeypatch, [ip])
    with pytest.raises(AddressRefused):
        ip_of(parse(f"git@{HOST}:x.git"), allow_internal=allow_internal)


@pytest.mark.parametrize("ip", ["10.0.0.5", "172.16.3.4", "192.168.1.9", "100.64.0.1", "fd00::5"])
def test_a_private_address_needs_the_tick(monkeypatch: pytest.MonkeyPatch, ip: str) -> None:
    resolver(monkeypatch, [ip])
    with pytest.raises(AddressRefused):
        ip_of(parse(f"git@{HOST}:x.git"), allow_internal=False)
    assert ip_of(parse(f"git@{HOST}:x.git"), allow_internal=True) == ip


def test_a_public_address_is_taken_and_one_bad_answer_among_good_ones_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver(monkeypatch, ["93.184.215.14"], ["93.184.215.14", "127.0.0.1"])
    assert ip_of(parse(f"https://{HOST}/x.git"), allow_internal=False) == "93.184.215.14"
    with pytest.raises(AddressRefused):
        ip_of(parse(f"https://{HOST}/x.git"), allow_internal=True)


def test_a_name_whose_server_never_answers_is_refused_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: release.wait(20) and [])
    monkeypatch.setattr(addresses, "LOOKUP_SECONDS", 0.2)
    begun = time.monotonic()
    try:
        with pytest.raises(AddressRefused, match=f"{HOST} took too long"):
            ip_of(parse(f"git@{HOST}:x.git"), allow_internal=False)
    finally:
        release.set()
    assert time.monotonic() - begun < 10


def test_a_name_nobody_knows_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def unknown(*args: Any, **kwargs: Any) -> Any:
        raise socket.gaierror("no such name")

    monkeypatch.setattr(socket, "getaddrinfo", unknown)
    with pytest.raises(AddressRefused):
        ip_of(parse(f"https://{HOST}/x.git"), allow_internal=False)
