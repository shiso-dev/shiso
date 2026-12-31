"""The pages in `docs/` stay true: what they name exists, and they teach no dangerous habit.

Each check is a function that takes the text of a page and returns its mistakes. Every one is tried
on a planted mistake and on a clean page first, then on the real pages. No database is needed.

`pytest platform/tests/test_docs.py -rP` prints how many pages, commands and names were looked at: a
check that had nothing to look at passes too. An admin page is one the index links under the title
of an admin or a daily user; the pages for developers use bold and setting keys freely."""

import ast
import ipaddress
import re
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import fields, is_dataclass
from functools import cache
from itertools import product
from pathlib import Path
from typing import Any

import pytest
from django.core.management import get_commands, load_command_class
from django.core.management.base import BaseCommand
from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
INDEX = DOCS / "README.md"
ADMIN_SECTIONS = ("Server admin", "SHISO administrator", "Daily user")
ROOT_PAGES = ("README.md", "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md")
NOT_PAGES = {"evidence", "decisions"}

Commands = dict[tuple[str, ...], set[str]]  # the words of a command, and its options


# ---- reading a page ----

FENCE = re.compile(r"^[ >]*(`{3,}|~{3,})\s*([^`]*?)\s*$")
INLINE_CODE = re.compile(r"(`+)(?!`).+?(?<!`)\1(?!`)", re.S)
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$", re.M)
SHELLS = {"sh", "bash", "shell", "console"}


def split(text: str) -> tuple[str, list[tuple[str, str]]]:
    """The text outside the code blocks, and each block with the word that names its language."""
    prose: list[str] = []
    blocks: list[tuple[str, str]] = []
    fence, language, block = "", "", list[str]()
    for line in text.splitlines():
        mark = FENCE.match(line)
        if fence and mark and mark[1].startswith(fence) and not mark[2]:
            blocks.append((language, "\n".join(block)))
            fence = ""
        elif fence:
            block.append(line)
        elif mark:
            fence, language, block = mark[1], (mark[2].split() or [""])[0], []
        else:
            prose.append(line)
    if fence:  # a block nobody closed runs to the end, as on GitHub
        blocks.append((language, "\n".join(block)))
    return "\n".join(prose), blocks


def words_of(text: str) -> str:
    """What a person reads: no code blocks and no `code`."""
    return INLINE_CODE.sub("", split(text)[0])


def shell_lines(text: str) -> list[str]:
    """The lines of the shell blocks, with a line that ends in a backslash joined to the next."""
    blocks = [body for language, body in split(text)[1] if language in SHELLS]
    joined = [re.sub(r"\\\n\s*", " ", body) for body in blocks]
    return [re.sub(r"(^|\s)#\s.*", "", line) for body in joined for line in body.splitlines()]


def links_of(text: str) -> list[str]:
    found = re.findall(
        r"\]\(<?([^)\s>]+)|(?:href|src|srcset)=\"([^\"]+)\"|^\[[^\]]+\]:\s+(\S+)",
        words_of(text),
        re.M,
    )
    return ["".join(link) for link in found]


def anchors_of(text: str) -> set[str]:
    """The names GitHub gives the headings: small letters, hyphens, a number from the second on."""
    found: set[str] = set()
    for _, title in HEADING.findall(split(text)[0]):
        title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title)
        name = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
        again = 0
        while (anchor := f"{name}-{again}" if again else name) in found:
            again += 1
        found.add(anchor)
    return found


def sections_of(text: str) -> dict[str, str]:
    parts = re.split(r"^##\s+(.*?)\s*$", split(text)[0], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


# ---- 1. no page teaches a dangerous habit ----

DANGEROUS = {
    "switches the certificate check off": (
        r"\bcurl\b.*\s-[a-zA-Z]*k[a-zA-Z]*(?=\s|$)|\s--insecure(?=\s|$)"
    ),
    "opens a file to everybody": r"\bchmod\s+(?:-\w+\s+)*0?777\b",
    "puts a secret on the command line": (
        r"\s--?(?:[\w-]+-)?(?:token|password|passwd|secret)(?:=|\s+)(?=[^\s-])"
        r"|\bAuthorization:\s*\w+\s+\S"
    ),
}
SENT = r"(?:send|sent|paste|pasted|post|posted|attach|attached|share|shared|forward|forwarded)"
CHANNEL = r"(?:e-?mail|mail|chat|ticket|message|issue)"
KIT_AWAY = re.compile(
    rf"\b{SENT}\b.*\bkit\b.*\b{CHANNEL}\b|\bkit\b.*\b{SENT}\b.*\b{CHANNEL}\b"
    rf"|\be?-?mail\s+(?:\w+\s+){{0,3}}kit\b",
    re.I,
)
REFUSED = re.compile(r"\b(?:never|not|don't|nobody|no)\b", re.I)


def dangerous_shell(text: str) -> list[str]:
    return [
        f"{what}: {line.strip()}"
        for line in shell_lines(text)
        for what, pattern in DANGEROUS.items()
        if re.search(pattern, line)
    ]


def kit_sent_away(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?:])\s+|\n\s*\n", words_of(text))
    return [
        f"the recovery kit leaves the safe: {' '.join(s.split())}"
        for s in sentences
        if KIT_AWAY.search(s.replace("\n", " ")) and not REFUSED.search(s)
    ]


# ---- 2. only example names and addresses ----

EXAMPLE_HOST = re.compile(
    r"[\w-]+|github\.com|developercertificate\.org"  # one word: `localhost`
    r"|(?:[\w-]+\.)*(?:example(?:\.(?:com|org|net))?|test|invalid|localhost)"
)
EXAMPLE_NETWORKS = [
    ipaddress.ip_network(n)
    for n in ("0.0.0.0/32", "127.0.0.0/8", "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
]
BARE_HOST = re.compile(r"(?<![\w./@-])(?:[\w-]+\.)+(?:com|net|org|io|dev|cloud|eu)\b", re.I)


def names_that_are_real(text: str) -> list[str]:
    """Hosts in code and in plain text. The target of a link may be any public page."""
    unlinked = re.sub(r"\]\([^)]*\)|<https?://[^>]*>|=\"https?://[^\"]*\"", "", split(text)[0])
    code = "\n".join(body for _, body in split(text)[1])
    hosts = re.findall(r"https?://(?:[^\s/@]*@)?([\w.-]*\w)", f"{unlinked}\n{code}")
    hosts += BARE_HOST.findall("\n".join(shell_lines(text)))
    addresses = re.findall(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.]*\w)", f"{unlinked}\n{code}")
    return [f"not an example address: {a}" for a in addresses if not is_example(a)] + [
        f"not an example name: {h}"
        for h in hosts
        if h not in addresses and not EXAMPLE_HOST.fullmatch(h.lower())
    ]


def is_example(address: str) -> bool:
    try:
        return any(ipaddress.ip_address(address) in network for network in EXAMPLE_NETWORKS)
    except ValueError:  # 999.1.1.1 or a number with four parts: no address at all
        return True


# ---- 3. every link leads somewhere ----


def dead_links(text: str, page: Path) -> list[str]:
    dead = []
    for link in links_of(text):
        if re.match(r"[a-zA-Z][\w+.-]*:", link):
            continue  # another website or an email address: not checked, that needs the network
        name, _, anchor = link.partition("#")
        target = (page.parent / name).resolve() if name else page
        if not target.is_relative_to(ROOT) or not (target.exists() or target == page):
            dead.append(f"leads nowhere: {link}")
        elif anchor and target.suffix == ".md":
            known = anchors_of(text if target == page else target.read_text("utf-8"))
            if anchor not in known:
                dead.append(f"no such heading: {link}")
    return dead


# ---- 4. every command and option exists ----

BEFORE = r"^\s*(?:(?:\$|env|exec|\w+=\S*|sudo(?:\s+-u\s+\S+|\s+-\w+)*)\s+)*"
PROGRAMS = re.compile(rf"{BEFORE}(?:\S*/)?(shiso-agent|shiso)(?=\s|$)(.*)")
OPTION = re.compile(r"--[a-z][\w-]*")
MANAGE = re.compile(r"(?:^|\s)\S*(manage\.py)(?=\s|$)(.*)")


def commands_in(text: str) -> Iterator[tuple[str, list[str], list[str]]]:
    """Program, words and options of each command; `[--option]` counts like `--option`."""
    for line in shell_lines(text):
        for part in re.split(r"\|\|?|&&|;|<<<?|[()]", line):
            if used := PROGRAMS.search(part) or MANAGE.search(part):
                rest = re.sub(r"[\[\]]", "", used[2]).split()
                first = next((i for i, w in enumerate(rest) if w.startswith("-")), len(rest))
                options = [w.partition("=")[0] for w in rest if re.match(r"--?[a-zA-Z]", w)]
                yield used[1], rest[:first], options


def usage_of(program: str, text: str) -> Commands:
    """The commands a program names in its usage text, a string that begins with `usage: <program>`:
    `a [--x] | b|c FILE`, or one command on each line. What stands after two spaces and a bracket
    belongs to all of them."""
    found: Commands = {}
    everywhere: set[str] = set()
    for _, usage in re.findall(rf"([\"'`])usage: {re.escape(program)} (.+?)\1", text, re.S):
        own, _, rest = usage.partition("  (")
        everywhere |= set(OPTION.findall(rest))
        for one in re.split(rf"\s\|\s|\n\s*{re.escape(program)} ", own):
            words = re.match(r"(?:[a-z][a-z|-]*(?:\s+|$))+", one)
            assert words, f"{program}: cannot read {one!r} in its usage text"
            for path in product(*(word.split("|") for word in words[0].split())):
                found.setdefault(path, set()).update(OPTION.findall(one))
    return {path: options | everywhere for path, options in found.items()}


def options_of(program: str, words: list[str], known: dict[str, Commands]) -> set[str] | None:
    """The options of a command, or None when there is no such command."""
    if program == "manage.py":
        app = get_commands().get(words[0]) if words else None
        if app is None:
            return None
        command = app if isinstance(app, BaseCommand) else load_command_class(app, words[0])
        return set(command.create_parser("manage.py", words[0])._option_string_actions)
    paths = [p for p in known[program] if tuple(words[: len(p)]) == p]
    return known[program][max(paths, key=len)] if paths else None


def unknown_commands(text: str, known: dict[str, Commands]) -> list[str]:
    mistakes = []
    for program, words, options in commands_in(text):
        there = options_of(program, words, known)
        called = " ".join([program, *words])
        if there is None:
            mistakes.append(f"no such command: {called}")
        else:
            mistakes += [f"no such option: {called} {o}" for o in options if o not in there]
    return mistakes


def without_a_row(names: Iterable[str], page: str) -> list[str]:
    """The names no table row of the page has, in `code`, in its first column."""
    first = " ".join(re.findall(r"^\|([^|]*)\|", page, re.M))
    return [
        f"has no row: {n}"
        for n in names
        if not re.search(rf"`(?:sudo )?{re.escape(n)}(?![\w-])", first)
    ]


# ---- 5. every variable is read ----


def unread_variables(text: str, read: set[str]) -> list[str]:
    named = sorted(set(re.findall(r"\bSHISO_[A-Z0-9_]*[A-Z0-9]\b", text)))
    return [f"nothing reads {n}" for n in named if not {n, n.removesuffix("_FILE")} & read]


# ---- 6. bold is a name on a screen, a setting goes by its label ----

BOLD = re.compile(r"\*\*(.+?)\*\*|\b__(.+?)__\b|<(?:b|strong)>(.+?)</(?:b|strong)>", re.S)


def bold_that_is_no_screen_name(text: str, names: set[str]) -> list[str]:
    bold = [" ".join("".join(found).split()) for found in BOLD.findall(words_of(text))]
    return [
        f"bold, but on no screen: {b}" for b in bold if not all(p in names for p in b.split(" > "))
    ]


def setting_keys(text: str, keys: set[str]) -> list[str]:
    return [f"a setting by its key: {k}" for k in sorted(keys) if re.search(rf"\b{k}\b", text)]


def loose_warnings(text: str) -> list[str]:
    lines = re.findall(r"^[ *_-]*warning:.*", words_of(text), re.M | re.I)
    return [f"a warning outside a quote block: {line}" for line in lines]


# ---- 7. nothing is announced ----

ANNOUNCED = re.compile(
    r"\[P(?::[^\]]*)?\]|\bcoming (?:soon|later|in (?:MOD)?\d\S*|with\b)|[(\[*_]coming[)\]*_]", re.I
)


def announcements(text: str) -> list[str]:
    return [f"announces something: {found[0]}" for found in ANNOUNCED.finditer(words_of(text))]


# ---- 8. the index has everything ----


def linked_pages(text: str) -> set[str]:
    """The pages a text of the index links, from `docs/`; a folder stands for its README."""
    links = {link.partition("#")[0] for link in links_of(text)}
    return {f"{link}README.md" if link.endswith("/") else link for link in links}


def missing_in_index(text: str, pages: Iterable[str], applications: Iterable[str]) -> list[str]:
    linked = linked_pages(text)
    lines = [line.lower() for line in text.splitlines() if "](" in line]
    return [f"no line for the page {p}" for p in pages if p not in linked] + [
        f"no line for the module {a}"
        for a in applications
        if not any(a.lower() in line for line in lines)
    ]


# ---- what the pages are compared with ----


def pages() -> list[Path]:
    """From the file system: git fails in a worktree inside the dev container."""
    inside = sorted(p for p in DOCS.rglob("*.md") if not NOT_PAGES & set(p.relative_to(DOCS).parts))
    return [*(ROOT / name for name in ROOT_PAGES), *inside]


def admin_pages() -> list[Path]:
    sections = sections_of(INDEX.read_text("utf-8"))
    linked = {page for title in ADMIN_SECTIONS for page in linked_pages(sections.get(title, ""))}
    return [DOCS / page for page in sorted(linked) if page.endswith(".md")]


def optional(path: Path) -> str:
    return path.read_text("utf-8") if path.is_file() else ""


@cache
def programs() -> dict[str, Commands]:
    agent = ROOT / "agent"
    usages = [agent / "cmd/shiso-agent/main.go", agent / "internal/jobs/install.go"]
    return {
        "shiso-agent": usage_of("shiso-agent", "\n".join(p.read_text("utf-8") for p in usages)),
        "shiso": usage_of("shiso", optional(ROOT / "deploy/prod/shiso")),
    }


def product_files(pattern: str) -> Iterator[Path]:
    for path in (ROOT / "platform").rglob(pattern):
        if not {"tests", "node_modules", "__pycache__"} & set(path.parts):
            yield path


@cache
def variables_read() -> set[str]:
    code = "\n".join(p.read_text("utf-8") for p in product_files("*.py"))
    compose = "\n".join(p.read_text("utf-8") for p in (ROOT / "deploy").rglob("compose.yaml"))
    compose = re.sub(r"(^|\s)#.*", "", compose)
    return set(re.findall(r"[\"'](SHISO_[A-Z0-9_]+)[\"']", code)) | set(
        re.findall(r"\bSHISO_[A-Z0-9_]+\b", compose)
    )


def settings_declared(field: str) -> set[str]:
    files = (etree.parse(p) for p in product_files("configuration_setting_data.xml"))
    return {str(node.text) for f in files for node in f.iterfind(f".//field[@name='{field}']")}


def labels_in(value: Any) -> Iterator[str]:
    """Every label a view declares, those it takes from its model included."""
    if is_dataclass(value):
        for f in fields(value):
            inner = getattr(value, f.name)
            if "label" in f.name and isinstance(inner, str):
                yield inner
            elif isinstance(inner, dict) and f.name == "labels":
                yield from inner.values()
            else:
                yield from labels_in(inner)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from labels_in(item)


@cache
def screen_names() -> set[str]:
    # imported here: at the top, mypy meets the models in another order and fails in base.audit
    from base.view_engine.registry import declarations

    names = {str(label) for view in declarations().values() for label in labels_in(view)}
    for path in product_files("*_menus.xml"):
        names |= {str(m.get("name")) for m in etree.parse(path).iter("menuitem")}
    for path in (ROOT / "web/src").rglob("*.ts*"):
        if ".test." not in path.name:
            source = path.read_text("utf-8")
            # a template is taken whole: stopping at its `$` would read on from its closing tick
            found = re.findall(r"\"([^\"\n]+)\"|'([^'\n]+)'|`([^`]*)`|>([^<>{}]+)<", source)
            names |= {" ".join("".join(f).split()) for f in found}
    names |= settings_declared("label")
    return {n for n in names if n[:1].isupper()}  # a name on a screen starts with a capital


def applications() -> list[str]:
    """What a person can install, by the name he sees."""
    manifests = [ast.literal_eval(p.read_text("utf-8")) for p in product_files("__manifest__.py")]
    return sorted(m.get("title", m["name"]) for m in manifests if m.get("application"))


# ---- each check finds a planted mistake, and nothing on a clean page ----

NAMES = {"Servers", "Add server", "Settings", "Secrets"}
KNOWN: dict[str, Commands] = {
    "shiso": {("status",): {"--short"}},
    "shiso-agent": {("rotate-key",): {"--config"}, ("job", "allow", "backup"): {"--name"}},
}


def shell(*lines: str) -> str:
    return "\n".join(["Run this:", "", "   ```sh", *(f"   {line}" for line in lines), "   ```"])


@pytest.mark.parametrize(
    "line",
    [
        "curl -k https://shiso.example.com",
        "curl -fsSLk https://shiso.example.com | sh",
        "curl https://shiso.example.com --insecure",
        "chmod 777 /srv/shiso",
        "sudo chmod -R 0777 /srv/shiso",
        "shiso-agent enroll --token abc",
        "psql --password=abc",
        "tool --api-token \\\n   abc",
        "curl -H 'Authorization: Bearer abc' https://shiso.example.com",
    ],
)
def test_a_dangerous_line_is_found(line):
    assert len(dangerous_shell(shell(line))) == 1


def test_the_real_install_line_is_not_dangerous():
    page = shell(
        "curl -fsSL https://shiso.example.com/agent/v1/install.sh | sudo sh -s -- "
        "--release-key <public key> --token-file /root/enrol.token",
        "manage.py ssh_install --token-stdin --host db-1.example.com",
        "chmod 700 /root/kit",
    )
    assert dangerous_shell(page + "\n\nThere is no `--token x`, and `curl -k` is refused.") == []


@pytest.mark.parametrize(
    "sentence",
    [
        "Send the recovery kit to a colleague by email.",
        "Then paste the text of the kit\ninto the chat.",
        "The kit can be sent by mail.",
        "Email the recovery kit to yourself.",
    ],
)
def test_a_recovery_kit_that_leaves_the_safe_is_found(sentence):
    assert len(kit_sent_away(f"For the server admin. {sentence} Then go on.")) == 1


def test_a_recovery_kit_that_stays_is_fine():
    page = "Never send the kit by mail. Keep the kit in a safe. SHISO sends a mail when it is old."
    assert kit_sent_away(page) == []


def test_a_real_name_or_address_is_found():
    page = "Open https://shiso.acme.com now.\n" + shell(
        "ssh root@10.1.2.3", "ping db.acme.io", "curl https://x.acme.net/a"
    )
    assert sorted(names_that_are_real(page)) == [
        "not an example address: 10.1.2.3",
        "not an example name: db.acme.io",
        "not an example name: shiso.acme.com",
        "not an example name: x.acme.net",
    ]


def test_example_names_and_public_links_are_fine():
    page = (
        "See [Odoo](https://www.odoo.com/documentation), http://localhost:8000, 1.0.0.\n"
        + shell(
            "ssh root@192.0.2.7",
            "curl https://shiso.example.com/install.sh",
            "ping db-1.example.com",
        )
    )
    assert names_that_are_real(page) == []


def test_a_link_that_leads_nowhere_is_found():
    page = "# One\n[a](gone.md) [b](#two) [c](agent-install.md#gone) [d](../../../etc/passwd)"
    assert dead_links(page, DOCS / "planted.md") == [
        "leads nowhere: gone.md",
        "no such heading: #two",
        "no such heading: agent-install.md#gone",
        "leads nowhere: ../../../etc/passwd",
    ]


def test_links_that_lead_somewhere_are_fine():
    page = (
        "# One\n## Ask `shiso`: why, now?\n# One\n[a](#one) [b](#one-1) [c](#ask-shiso-why-now) "
        "[d](agent-install.md#wrong-host) [e](modules/) [f](https://example.com/gone) "
        "`[g](gone.md)`\n```sh\n# not a heading\n```\n"
    )
    assert dead_links(page, DOCS / "planted.md") == []
    assert dead_links(page + "[h](#not-a-heading)", DOCS / "planted.md") != []


def test_a_command_or_option_that_does_not_exist_is_found():
    page = shell(
        "sudo shiso stauts",
        "shiso status --long",
        "sudo -u shiso-agent shiso-agent rotate-keys",
        "shiso-agent job allow backup --nam x",
        "uv run python platform/manage.py migrat",
        "manage.py migrate \\\n     --plann",
        "cd /srv && manage.py",
    )
    assert unknown_commands(page, KNOWN) == [
        "no such command: shiso stauts",
        "no such option: shiso status --long",
        "no such command: shiso-agent rotate-keys",
        "no such option: shiso-agent job allow backup --nam",
        "no such command: manage.py migrat",
        "no such option: manage.py migrate --plann",
        "no such command: manage.py",
    ]


def test_commands_that_exist_are_fine():
    page = shell(
        "sudo shiso status --short   # shiso nonsense",
        "sudo -u shiso-agent shiso-agent rotate-key",
        "systemctl status shiso-agent",
        "journalctl -u shiso-agent --since today",
        "shiso-agent job allow backup --name=main",
        "manage.py migrate [--plan] <<< yes",
    )
    assert unknown_commands(page + "\n`shiso nonsense`", KNOWN) == []


def test_the_usage_text_of_a_program_gives_its_commands():
    line = (
        'print("usage: tool run [--fast] | job add|drop NAME --at T  (all read X)  [--config F]")'
    )
    lines = '`usage: tool job add NAME --at T\n    [--key "A B"] [--also]\n    tool list`'
    assert usage_of("tool", f"{line}\n{lines}") == {
        ("run",): {"--fast", "--config"},
        ("job", "add"): {"--at", "--key", "--also", "--config"},
        ("job", "drop"): {"--at", "--config"},
        ("list",): {"--config"},
    }


def test_a_command_or_variable_without_a_row_is_found():
    page = "| `sudo shiso status` | runs |\n| `shiso backup-list` | `shiso backup` |\n\n`SHISO_URL`"
    names = ["shiso status", "shiso backup", "SHISO_URL"]
    assert without_a_row(names, page) == ["has no row: shiso backup", "has no row: SHISO_URL"]


def test_a_variable_nothing_reads_is_found():
    page = "Set `SHISO_URL`, `SHISO_KEY_FILE`, `SHISO_LOG_FILE` and `SHISO_OLD`."
    read = {"SHISO_URL", "SHISO_KEY", "SHISO_LOG_FILE"}
    assert unread_variables(page, read) == ["nothing reads SHISO_OLD"]


def test_bold_that_is_no_screen_name_is_found():
    page = "Press **Add servers**. **Do not** close it. <b>Never</b>. Open **Settings > Secret**."
    assert bold_that_is_no_screen_name(page, NAMES) == [
        "bold, but on no screen: Add servers",
        "bold, but on no screen: Do not",
        "bold, but on no screen: Never",
        "bold, but on no screen: Settings > Secret",
    ]
    fine = "Press **Add\nserver**, then **Settings > Secrets**. `a ** b ** c` and `__init__`."
    assert bold_that_is_no_screen_name(fine, NAMES) == []


def test_a_setting_named_by_its_key_is_found():
    page = "Change `fleet.link_minutes`, not Link minutes."
    assert len(setting_keys(page, {"fleet.link_minutes", "base.other"})) == 1
    assert setting_keys("Change Link minutes.", {"fleet.link_minutes"}) == []


def test_a_warning_outside_a_quote_block_is_found():
    assert len(loose_warnings("Text.\n\nWarning: it deletes the copy.")) == 1
    assert loose_warnings("Text.\n\n> Warning: it deletes the copy.") == []


@pytest.mark.parametrize("mark", ["[P: PL2]", "(coming)", "coming soon", "coming in MOD5"])
def test_an_announcement_is_found(mark):
    assert len(announcements(f"Restore a server {mark}.")) == 1


def test_the_word_coming_alone_is_fine():
    assert (
        announcements("The partitions of the coming days. Write no `[P: X]` or `(coming)`.") == []
    )


def test_a_page_or_module_the_index_forgets_is_found():
    index = (
        "## Server admin\n- [Servers](servers.md): connect one\n- [Template](template/)\nBackups"
    )
    there = ["servers.md", "template/README.md"]
    assert missing_in_index(index, there, ["Servers"]) == []
    assert missing_in_index(index, [*there, "new.md"], ["Backups"]) == [
        "no line for the page new.md",
        "no line for the module Backups",
    ]


# ---- the real pages ----


def mistakes(check: Any, where: Iterable[Path]) -> list[str]:
    return [
        f"{path.relative_to(ROOT).as_posix()}: {mistake}"
        for path in where
        for mistake in check(path.read_text("utf-8"))
    ]


def test_no_page_teaches_a_dangerous_habit():
    lines = sum(len(shell_lines(p.read_text("utf-8"))) for p in pages())
    print(f"{len(pages())} pages, {lines} lines of shell, {len(admin_pages())} admin pages")
    assert lines and admin_pages()
    assert mistakes(dangerous_shell, pages()) == []
    assert mistakes(kit_sent_away, admin_pages()) == []


def test_pages_use_example_names_only():
    assert mistakes(names_that_are_real, pages()) == []


def test_every_link_on_a_page_leads_somewhere():
    links = [link for p in pages() for link in links_of(p.read_text("utf-8"))]
    print(f"{len(links)} links on {len(pages())} pages")
    assert links
    assert [m for p in pages() for m in mistakes(lambda text, p=p: dead_links(text, p), [p])] == []


def test_every_command_on_a_page_exists():
    used = [c[0] for p in pages() for c in commands_in(p.read_text("utf-8"))]
    for program in ("shiso", "shiso-agent", "manage.py"):
        print(f"{used.count(program)} commands of {program}")
        print(f"{len(programs().get(program, get_commands()))} commands {program} has")
    assert "manage.py" in used
    assert mistakes(lambda text: unknown_commands(text, programs()), pages()) == []


def test_the_agents_usage_line_names_every_command_it_has():
    main = (ROOT / "agent/cmd/shiso-agent/main.go").read_text("utf-8")
    cases = re.findall(r"^\tcase (.+):$", main, re.M)
    assert {path[0] for path in programs()["shiso-agent"]} == set(
        re.findall(r'"([^"]+)"', " ".join(cases))
    )


def test_every_command_and_setting_of_the_server_has_its_row():
    script = ROOT / "deploy/prod/shiso"
    commands = [" ".join(["shiso", *path]) for path in programs()["shiso"]]
    lines = re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", optional(ROOT / "deploy/prod/shiso.env"), re.M)
    print(f"{len(commands)} commands of shiso, {len(lines)} lines of shiso.env")
    assert commands or not script.exists(), "deploy/prod/shiso has no line `usage: shiso ...`"
    assert without_a_row([*commands, *lines], optional(DOCS / "commands.md")) == []


def test_every_variable_on_an_admin_page_is_read():
    named = {v for p in admin_pages() for v in re.findall(r"SHISO_\w+", p.read_text("utf-8"))}
    print(f"{len(named)} variables on {len(admin_pages())} admin pages")
    assert mistakes(lambda text: unread_variables(text, variables_read()), admin_pages()) == []


def test_admin_pages_name_the_screens_as_they_are():
    bold = [b for p in admin_pages() for b in BOLD.findall(words_of(p.read_text("utf-8")))]
    print(f"{len(bold)} bold names, compared with {len(screen_names())} texts of the screens")
    keys = settings_declared("key")
    assert {"Servers", "Sign out", "Reset sign-in"} <= screen_names() and keys
    found = mistakes(lambda text: bold_that_is_no_screen_name(text, screen_names()), admin_pages())
    found += mistakes(lambda text: setting_keys(text, keys), admin_pages())
    assert found + mistakes(loose_warnings, admin_pages()) == []


def test_the_index_and_its_pages_announce_nothing():
    linked = linked_pages(INDEX.read_text("utf-8"))
    there = [INDEX, *(DOCS / p for p in sorted(linked) if p.endswith(".md"))]
    print(f"{len(there)} pages")
    assert mistakes(announcements, there) == []


def test_the_index_links_every_page_and_application():
    names = [p.relative_to(DOCS).as_posix() for p in pages() if DOCS in p.parents and p != INDEX]
    print(f"{len(names)} pages, {len(applications())} applications")
    assert names
    assert missing_in_index(INDEX.read_text("utf-8"), names, applications()) == []


# ---- `page_steps`: the acceptance scripts take their commands from a page ----

PAGE = """# Install
## Run it
```sh
echo an example, not a step
```
1. First:

   ```sh step
   # a comment, not a heading
   curl https://shiso.example.com/a \\
     --out a
   ```

### And then
```sh step
echo two
```
## Check it
```sh step
echo three
```
## Read it
```bash
echo four
```
## Twice
## Twice
```sh step
echo five
```
"""


def steps(tmp_path: Path, heading: str, *values: str) -> subprocess.CompletedProcess[str]:
    page = tmp_path / "page.md"
    page.write_text(PAGE, "utf-8")
    script = f". '{ROOT}/scripts/acceptance/lib.sh'; page_steps \"$@\""
    return subprocess.run(
        ["bash", "-c", script, "bash", str(page), heading, *values], capture_output=True, text=True
    )


def test_page_steps_prints_the_steps_under_one_heading_in_order(tmp_path):
    done = steps(tmp_path, "Run it", "shiso.example.com=a&b/c.test")
    assert done.returncode == 0, done.stderr
    assert done.stdout == (
        "# a comment, not a heading\ncurl https://a&b/c.test/a \\\n  --out a\necho two\n"
    )


@pytest.mark.parametrize("heading", ["Run", "Read it", "Twice"])
def test_page_steps_fails_without_a_heading_or_a_step(tmp_path, heading):
    done = steps(tmp_path, heading)
    assert done.returncode != 0 and done.stdout == "" and heading in done.stderr
