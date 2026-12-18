"""The one list of licences SHISO accepts in a dependency (decision 0162).

Read by scripts/check_licenses.py (Python), check_npm_licenses.py (npm) and check_go_licenses.py
(Go). Each gate only parses its own ecosystem's spelling into an SPDX id; whether the id is
acceptable is decided here. Standard library only: the Go gate runs under a plain `python3`.
"""

ALLOWED_SPDX = frozenset(
    {
        "MIT",
        "0BSD",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "BSD-4-Clause",
        "Apache-2.0",
        "ISC",
        "PSF-2.0",
        "Python-2.0",
        "LGPL-2.1-only",
        "LGPL-2.1-or-later",
        "LGPL-3.0-only",
        "LGPL-3.0-or-later",
        "MPL-2.0",
        "AGPL-3.0-only",
        "AGPL-3.0-or-later",
        "Unlicense",
        "BlueOak-1.0.0",  # owner, 18 Dec 2026: permissive, with a patent grant
    }
)


def is_allowed(spdx_id: str) -> bool:
    """SPDX ids are case-insensitive."""
    return spdx_id.lower() in {allowed.lower() for allowed in ALLOWED_SPDX}
