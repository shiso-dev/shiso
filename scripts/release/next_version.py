"""Print a version newer than the project's and every tag's, for a test release:
uv run python scripts/release/next_version.py
"""

import tomllib

from packaging.version import Version
from prepare import ROOT, VERSION, git


def main() -> None:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    released = [tag for tag in git("tag", "--list").split() if VERSION.fullmatch(tag)]
    newest = max(map(Version, [tomllib.loads(text)["project"]["version"], *released]))
    major, minor, patch = newest.release
    print(f"{major}.{minor}.{patch + 1}")


if __name__ == "__main__":
    main()
