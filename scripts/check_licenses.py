"""CI license gate (P05). Run in the project env: `uv run python scripts/check_licenses.py`.

Fails when (1) a direct dependency in pyproject.toml is missing from THIRD_PARTY.md, or
(2) an installed distribution's license is not on the allowlist and is not listed in the
"Reviewed license exceptions" section of THIRD_PARTY.md. Unknown licenses fail until reviewed.
"""

import re
import sys
import tomllib
from importlib.metadata import distributions
from pathlib import Path

# Lower-cased, punctuation-stripped markers for the allowed SPDX ids and common legacy spellings.
ALLOWED = {
    "mit", "mit license", "bsd", "bsd license", "bsd-2-clause", "bsd-3-clause",
    "3-clause bsd license", "apache-2.0", "apache software license", "isc", "isc license",
    "psf-2.0", "python-2.0", "python software foundation license", "lgpl-2.1-only",
    "lgpl-2.1-or-later", "lgpl-3.0-only", "lgpl-3.0-or-later", "gnu lesser general public license",
    "mpl-2.0", "mozilla public license 2.0", "mozilla public license 2.0 (mpl 2.0)",
    "agpl-3.0-only", "agpl-3.0-or-later", "unlicense", "the unlicense",
    "blueoak-1.0.0",  # owner, 18 Dec 2026: permissive, with a patent grant
}  # fmt: skip


def norm_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def direct_dependencies(pyproject: dict) -> set[str]:
    specs = list(pyproject["project"].get("dependencies", []))
    for group in pyproject.get("dependency-groups", {}).values():
        specs += [s for s in group if isinstance(s, str)]
    names = (re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", s) for s in specs)
    return {norm_name(m[0]) for m in names if m}


def _section(text: str, heading: str) -> str:
    m = re.search(rf"^#+\s*{heading}.*?$(.*?)(?=^#|\Z)", text, re.S | re.M | re.I)
    return m.group(1) if m else ""


def first_cells(markdown: str) -> list[str]:
    """First column of each markdown table row (header and separator rows included; harmless)."""
    return [m.group(1) for m in re.finditer(r"^\|([^|\n]*)\|", markdown, re.M)]


def listed_names(markdown: str) -> set[str]:
    tokens = (re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]*", c) for c in first_cells(markdown))
    return {norm_name(t) for ts in tokens for t in ts}


def license_ok(dist_license: str) -> bool:
    """True if the whole string is allowed, or every AND-term has an allowed OR-alternative."""
    text = dist_license.strip()
    if text.lower() in ALLOWED:
        return True
    # shortcut: parentheses are dropped, so "A OR (B AND C)" is read as "(A OR B) AND C"; revisit
    # if a dependency ever ships such an expression
    expr = re.sub(r"[()]", "", text)
    return bool(expr) and all(
        any(a.strip().lower() in ALLOWED for a in re.split(r"\s+OR\s+", term, flags=re.I))
        for term in re.split(r"\s+AND\s+", expr, flags=re.I)
    )


def dist_licenses(meta) -> list[str]:
    """Candidate license strings, most precise first: SPDX expression, classifiers, free text."""
    out = [meta.get("License-Expression") or ""]
    classifiers = meta.get_all("Classifier") or []
    out += [c.split("::")[-1].strip() for c in classifiers if c.startswith("License ::")]
    free = (meta.get("License") or "").strip()
    out.append(free if len(free) < 80 and "\n" not in free else "")  # long text = full license body
    return [o for o in out if o]


def check(pyproject: dict, third_party: str, dists: list[tuple[str, list[str]]]) -> list[str]:
    errors = []
    listed = listed_names(third_party)
    for dep in sorted(direct_dependencies(pyproject)):
        if dep not in listed:
            errors.append(f"direct dependency '{dep}' is not in THIRD_PARTY.md")
    exceptions = listed_names(_section(third_party, "Reviewed license exceptions"))
    for name, licenses in dists:
        if norm_name(name) in exceptions:
            continue
        if not any(license_ok(lic) for lic in licenses):
            errors.append(f"license of '{name}' not on allowlist: {licenses or 'unknown'}")
    return errors


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    third_party = (root / "THIRD_PARTY.md").read_text(encoding="utf-8")
    found = {(d.metadata["Name"], tuple(dist_licenses(d.metadata))) for d in distributions()}
    dists = sorted(found)
    for name, lics in dists:
        print(f"{name}: {' | '.join(lics) or 'UNKNOWN'}")
    errors = check(pyproject, third_party, [(n, list(lics)) for n, lics in dists])
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
