"""Write the version of a release everywhere: uv run python scripts/release/prepare.py VERSION

VERSION is the text of the tag, for example 1.0.0-beta.1. Changes pyproject.toml, uv.lock, the web
client's two package files, the API file, the series (the first two numbers) in the version of every
core module, of the add-on template and of the two example modules, and the date of the version's
section in CHANGELOG.md. Everything is checked before the first file is written; if `uv lock` then
fails, the files get their old content back. It makes no commit and no tag.
"""

import argparse
import re
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from notes import release_section
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]
NUMBER = r"(0|[1-9][0-9]*)"
VERSION = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}(-(alpha|beta|rc)\.{NUMBER})?")
GUIDE = "docs/modules/write-your-first-module.md"
EXAMPLES = (
    "docs/modules/template/__manifest__.py",
    "platform/tests/addons/signin_example/__manifest__.py",
    "platform/tests/sample_extension/__manifest__.py",
)


def git(*arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True
    ).stdout


def check(version: str) -> None:
    if not VERSION.fullmatch(version):
        sys.exit(
            f"{version!r} is not a version like 1.0.0, 1.0.0-alpha.1, 1.0.0-beta.1, 1.0.0-rc.1"
        )
    if git("status", "--porcelain", "--untracked-files=no"):
        sys.exit("There are uncommitted changes. Commit them first.")
    released = [tag for tag in git("tag", "--list").split() if VERSION.fullmatch(tag)]
    if released and Version(version) <= Version(last := max(released, key=Version)):
        sys.exit(f"{version} is not newer than the last tag, {last}")


class Edits(dict[str, str]):
    """File name -> its new text."""

    def text(self, name: str) -> str:
        return self.get(name) or (ROOT / name).read_text(encoding="utf-8")

    def replace(self, name: str, before: str, old: str, new: str, times: int = 1) -> None:
        """Put `new` for `old` where it follows the pattern `before`, exactly `times` times."""
        pattern = rf"({before}){re.escape(old)}"
        self[name], found = re.subn(pattern, lambda m: m[1] + new, self.text(name), flags=re.M)
        if found != times:
            sys.exit(f"{name}: {old} was expected {times} time(s) after {before!r}, found {found}")


def edits_for(version: str) -> Edits:
    edits = Edits()
    old = tomllib.loads(edits.text("pyproject.toml"))["project"]["version"]
    edits.replace("pyproject.toml", '^version = "', f'{old}"', f'{version}"')
    web = r'"name": "shiso-web",\s+"version": "'
    edits.replace("web/package.json", web, f'{old}"', f'{version}"')
    edits.replace("web/package-lock.json", web, f'{old}"', f'{version}"', times=2)
    api = r'"title": "SHISO API",\s+"version": "'
    edits.replace("docs/api/openapi.json", api, f'{old}"', f'{version}"')

    old_series, series = (".".join(v.split(".")[:2]) for v in (old, version))
    core = [p.relative_to(ROOT).as_posix() for p in ROOT.glob("platform/*/__manifest__.py")]
    for name in (*core, *EXAMPLES, GUIDE):
        edits.replace(name, '"version": "', f"{old_series}.", f"{series}.")
    edits.replace(GUIDE, "Five numbers, `", f"{old_series}.", f"{series}.")
    edits.replace(GUIDE, r"the SHISO series \(`", f"{old_series}`", f"{series}`")

    changelog = edits.text("CHANGELOG.md")
    release_section(changelog, version)  # stops here when there is nothing to publish
    heading = f"## [{version}]"
    dated = f"{heading} - {datetime.now(UTC).date()}"
    edits["CHANGELOG.md"] = re.sub(rf"^{re.escape(heading)}.*$", dated, changelog, flags=re.M)
    return edits


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the version of a release everywhere.")
    parser.add_argument("version")
    version = parser.parse_args().version
    check(version)
    edits = edits_for(version)
    before = {name: (ROOT / name).read_bytes() for name in (*edits, "uv.lock")}
    try:
        for name, text in edits.items():
            (ROOT / name).write_text(text, encoding="utf-8", newline="\n")
        subprocess.run(["uv", "lock"], cwd=ROOT, check=True)
    except BaseException:
        for name, content in before.items():
            (ROOT / name).write_bytes(content)
        raise
    print(f"Prepared {version} in {len(before)} files. Look at `git diff`, then commit.")


if __name__ == "__main__":
    main()
