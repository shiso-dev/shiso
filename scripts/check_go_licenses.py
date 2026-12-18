"""Go half of the CI license gate (A2). Run from the repo root:
`python scripts/check_go_licenses.py`.

Reads `go list -deps -json=Module ./...` (the linux/amd64 build, no cgo) in agent/ and fails when a
third-party module (1) has no row in
THIRD_PARTY.md or (2) carries a license that is not on the same allowlist as the Python gate
(scripts/check_licenses.py) and is not in "Reviewed license exceptions". Needs the modules in the
module cache (`go mod download`). With no third-party module it prints so and passes.
`--selftest` checks the classifier and the rules without Go.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_licenses import _section, first_cells, license_ok  # noqa: E402  (the shared allowlist)

LICENSE_FILE = re.compile(r"^(licen[cs]e|copying|unlicense)([-._].*)?$", re.I)


def detect(text: str) -> str | None:
    """SPDX id of a license text, by its standard wording; None when not recognised."""
    t = " ".join(text.split()).lower()
    if "apache license" in t and "version 2.0" in t:
        return "Apache-2.0"
    if "mozilla public license" in t and "2.0" in t:
        return "MPL-2.0"
    if "permission is hereby granted, free of charge" in t:
        return "MIT"
    if "permission to use, copy, modify, and/or distribute this software for any purpose" in t:
        return "ISC"
    if "redistribution and use in source and binary forms" in t:
        return "BSD-3-Clause" if "neither the name" in t else "BSD-2-Clause"
    if "free and unencumbered software released into the public domain" in t:
        return "Unlicense"
    return None


def module_licenses(directory: str) -> list[str]:
    files = [p for p in Path(directory).iterdir() if p.is_file() and LICENSE_FILE.match(p.name)]
    found = (detect(p.read_text(encoding="utf-8", errors="replace")) for p in files)
    return [lic for lic in found if lic]


def check(modules: list[dict], third_party: str, licenses_of) -> list[str]:
    errors = []
    listed = first_cells(third_party)
    exceptions = first_cells(_section(third_party, "Reviewed license exceptions"))
    for m in modules:
        if m.get("Main"):
            continue
        path = m["Path"]
        if not any(path in cell for cell in listed):
            errors.append(f"Go module '{path}' is not in THIRD_PARTY.md")
        if any(path in cell for cell in exceptions):
            continue
        lics = licenses_of(m)
        # shortcut: one allowed license among several files counts (dual-licensed modules);
        # an AND of files is not modelled. Revisit if a module ships both a permissive and a
        # restrictive license file.
        if not any(license_ok(lic) for lic in lics):
            errors.append(f"license of Go module '{path}' not on allowlist: {lics or 'unknown'}")
    return errors


def go_modules(agent_dir: Path) -> list[dict]:
    """The modules compiled into the shipped Linux build (`go list -deps`), not the whole module
    graph: `go list -m all` also names modules that only other platforms or tests would need,
    and their sources are not downloaded."""
    out = subprocess.run(
        ["go", "list", "-deps", "-json=Module", "./..."],
        cwd=agent_dir,
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "GOOS": "linux", "GOARCH": "amd64", "CGO_ENABLED": "0"},
    ).stdout
    decoder, pos, modules = json.JSONDecoder(), 0, {}
    while pos < len(out):
        obj, end = decoder.raw_decode(out, pos)
        module = obj.get("Module")
        if module:  # the standard library has none
            modules[module["Path"]] = module
        pos = end
        while pos < len(out) and out[pos].isspace():
            pos += 1
    return list(modules.values())


def selftest() -> None:
    assert (
        detect("MIT License\n\nPermission is hereby granted, free of charge, to any person")
        == "MIT"
    )
    assert detect("Apache License\nVersion 2.0, January 2004") == "Apache-2.0"
    bsd2 = "Redistribution and use in source and binary forms, with or without modification"
    assert detect(bsd2) == "BSD-2-Clause"
    assert detect(bsd2 + " Neither the name of the copyright holder") == "BSD-3-Clause"
    assert detect("GNU GENERAL PUBLIC LICENSE Version 3") is None
    tp = (
        "| go.etcd.io/bbolt | v1 | MIT |\n| golang.org/x/sys | v1 | BSD-3-Clause |\n\n"
        "## Reviewed license exceptions\n\n| odd.example/m | Custom | ok |\n"
    )
    mods = [
        {"Path": "github.com/shiso-dev/shiso/agent", "Main": True},
        {"Path": "go.etcd.io/bbolt"},
        {"Path": "golang.org/x/sys"},
        {"Path": "odd.example/m"},
    ]
    lic = {"go.etcd.io/bbolt": ["MIT"], "golang.org/x/sys": ["BSD-3-Clause"], "odd.example/m": []}
    assert check(mods, tp, lambda m: lic[m["Path"]]) == []
    errs = check(
        mods + [{"Path": "evil.example/gpl"}], tp, lambda m: lic.get(m["Path"], ["GPL-3.0-only"])
    )
    assert (
        len(errs) == 2 and "not in THIRD_PARTY.md" in errs[0] and "not on allowlist" in errs[1]
    ), errs
    assert check([{"Path": "go.etcd.io/bbolt"}], tp, lambda m: [])[0].endswith("unknown")
    print("selftest ok")


def main() -> int:
    if "--selftest" in sys.argv:
        selftest()
        return 0
    root = Path(__file__).resolve().parent.parent
    third_party = (root / "THIRD_PARTY.md").read_text(encoding="utf-8")
    modules = go_modules(root / "agent")
    third = [m for m in modules if not m.get("Main")]
    if not third:
        print("no third-party Go modules (standard library only)")

    def licenses_of(m: dict) -> list[str]:
        if not m.get("Dir"):
            raise SystemExit(
                f"module {m['Path']} is not in the module cache; run `go mod download` first"
            )
        lics = module_licenses(m["Dir"])
        print(f"{m['Path']} {m.get('Version', '')}: {' | '.join(lics) or 'UNKNOWN'}")
        return lics

    errors = check(modules, third_party, licenses_of)
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
