"""Print the notes of a release, made from its section of CHANGELOG.md. Standard library only.

notes.py VERSION --fingerprint SHA256 --image NAME@sha256:DIGEST [--image ...] [--load-table FILE]
    --fingerprint  SHA-256 of agent/release-key.pub
    --image        one line for each image of the release
    --load-table   a Markdown table with the results of the load test
"""

import argparse
import re
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "Before you upgrade"
PARTS = (BEFORE, "Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")
ACCOUNT = re.compile(r"(?<![\w`.-])@\w[\w-]*")  # GitHub would notify that person


def release_section(changelog: str, version: str) -> dict[str, str]:
    """The filled parts of one version's section; the text above the first part has the key "".

    A release is a security release exactly when "Security" is one of the keys.
    """
    heading = rf"^## \[{re.escape(version)}\](?: - \d{{4}}-\d\d-\d\d)?$"
    found = re.findall(rf"{heading}\n(.*?)(?=^## |\Z)", changelog, re.M | re.S)
    if len(found) != 1:
        sys.exit(f"CHANGELOG.md must have exactly one section '## [{version}]', not {len(found)}")
    if account := ACCOUNT.search(found[0]):
        sys.exit(f"CHANGELOG.md: section {version} names the account {account[0]}")
    text = re.sub(r"<!--.*?-->", "", found[0], flags=re.S)
    first, *rest = re.split(r"^### (.+)$", text, flags=re.M)
    names = [name.strip() for name in rest[::2]]
    if wrong := [n for n in names if n not in PARTS or names.count(n) > 1]:
        sys.exit(f"CHANGELOG.md: section {version}: unknown or repeated part {wrong[0]!r}")
    parts = zip(["", *names], [first, *rest[1::2]], strict=True)
    filled = {name: body.strip() for name, body in parts if body.strip()}
    if not filled:
        sys.exit(f"CHANGELOG.md: section {version} is empty")
    return filled


def release_notes(section: dict[str, str], fingerprint: str, images: list[str], load: str) -> str:
    nothing = "The changelog names no step by hand for this version."
    out = [f"## {BEFORE}", section.get(BEFORE, nothing), "## What is new"]
    for name, body in section.items():
        if name != BEFORE:
            out += [f"### {name}", body] if name else [body]
    if load:
        out += ["## Load test", load]
    out += [
        "## Check this release",
        "The release key. `sha256sum release-key.pub`, run on the file attached to this release, "
        "must print:",
        f"```\n{fingerprint}\n```",
        "Then compare `--release-key` in the install command that SHISO shows you with the text of "
        "that file, before you run the command.",
        "The images. `docker pull` with the full line fetches exactly this image, or fails:",
        "```\n" + "\n".join(images) + "\n```",
    ]
    return "\n\n".join(out) + "\n"


def _matching(pattern: str) -> Callable[[str], str]:
    def check(text: str) -> str:
        if not re.fullmatch(pattern, text):
            raise argparse.ArgumentTypeError(f"{text!r} does not look like {pattern}")
        return text

    return check


def main() -> None:
    parser = argparse.ArgumentParser(description="Print the notes of a release.")
    parser.add_argument("version")
    parser.add_argument("--fingerprint", required=True, type=_matching("[0-9a-f]{64}"))
    image = _matching(r"[\w./:-]+@sha256:[0-9a-f]{64}")
    parser.add_argument("--image", required=True, action="append", type=image)
    parser.add_argument("--load-table", type=Path)
    args = parser.parse_args()
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    section = release_section(changelog, args.version)
    load = args.load_table.read_text(encoding="utf-8").strip() if args.load_table else ""
    sys.stdout.write(release_notes(section, args.fingerprint, args.image, load))


if __name__ == "__main__":
    main()
