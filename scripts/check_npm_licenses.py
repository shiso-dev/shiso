"""Check every npm lockfile v3 package and direct dependency against THIRD_PARTY.md.

Run from the repo root: uv run python scripts/check_npm_licenses.py.
Unknown licenses fail closed; npm's allowlist is narrower than the Python/Go allowlist.
"""

import json
import re
import sys
from pathlib import Path


def permitted(token: str) -> bool:
    return token in {"MIT", "Apache-2.0", "ISC", "BSD", "0BSD", "BlueOak-1.0.0"} or bool(
        re.fullmatch(r"BSD-[A-Za-z0-9.-]+", token)
    )


class Expression:
    """Recursive-descent reader of SPDX tokens: OR of ANDs of licenses or (groups)."""

    def __init__(self, tokens: list[str]) -> None:
        self.tokens = tokens
        self.position = 0

    def factor(self) -> bool:
        token = self.tokens[self.position]
        self.position += 1
        if token == "(":
            result = self.disjunction()
            if self.tokens[self.position] != ")":
                raise ValueError("unclosed license group")
            self.position += 1
            return result
        if token in {"AND", "OR", ")"}:
            raise ValueError("expected a license")
        return permitted(token)

    def conjunction(self) -> bool:
        result = self.factor()
        while self.position < len(self.tokens) and self.tokens[self.position] == "AND":
            self.position += 1
            right = self.factor()
            result = result and right
        return result

    def disjunction(self) -> bool:
        result = self.conjunction()
        while self.position < len(self.tokens) and self.tokens[self.position] == "OR":
            self.position += 1
            right = self.conjunction()
            result = result or right
        return result


def license_ok(expression: str) -> bool:
    """Parse SPDX AND/OR groups; one permitted OR alternative is sufficient."""
    tokens = re.findall(r"\(|\)|[A-Za-z0-9.+-]+", expression)
    if "".join(tokens) != re.sub(r"\s", "", expression):
        return False
    reader = Expression(tokens)
    try:
        result = reader.disjunction()
        return reader.position == len(tokens) and result
    except (IndexError, ValueError):
        return False


def check(lock: dict, third_party: str) -> list[str]:
    if lock.get("lockfileVersion") != 3 or "" not in lock.get("packages", {}):
        return ["expected package-lock.json v3 with a root package"]
    cells = re.findall(r"^\|\s*([^|\n]+)\|", third_party, re.M)
    listed = {cell.strip().strip("`") for cell in cells}
    section = re.search(
        r"^## Reviewed license exceptions\s*$(.*?)(?=^#|\Z)", third_party, re.M | re.S
    )
    exceptions = {
        cell.strip().strip("`")
        for cell in re.findall(r"^\|\s*([^|\n]+)\|", section[1] if section else "", re.M)
    }
    packages = lock["packages"]
    errors = []
    for group in ("dependencies", "devDependencies", "optionalDependencies"):
        for name in sorted(packages[""].get(group, {})):
            if name not in listed:
                errors.append(f"direct npm dependency '{name}' is not in THIRD_PARTY.md")
    for path, package in sorted(packages.items()):
        if not path:
            continue
        name = package.get("name", path.rsplit("node_modules/", 1)[-1])
        license = package.get("license", "")
        if name not in exceptions and (not isinstance(license, str) or not license_ok(license)):
            errors.append(f"license of '{name}' ({path}) not on allowlist: {license or 'unknown'}")
    return errors


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    lock = json.loads((root / "web/package-lock.json").read_text(encoding="utf-8"))
    errors = check(lock, (root / "THIRD_PARTY.md").read_text(encoding="utf-8"))
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    if not errors:
        print(f"npm licenses: {len(lock['packages']) - 1} packages checked")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
