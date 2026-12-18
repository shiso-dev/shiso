"""The schema-owner credentials of the prune jobs (decisions 0059, 0132, 0171 point 6).

Only the prune worker (`prune_worker.py`) loads this module: `SHISO_MIGRATE_DB_PASSWORD` is named
nowhere the main worker loads. The runtime role may not delete or update append-only tables, so an
`as_owner` job runs as `shiso_migrate`, as `scripts/prune_*.sh` do.
"""

import os

from workflows.activities import _non_retryable

PASSWORD_VARIABLE = "SHISO_MIGRATE_DB_PASSWORD"
OWNER_ROLE = "shiso_migrate"


def password() -> str:
    return os.environ.get(PASSWORD_VARIABLE, "")


def environment(command: str) -> dict[str, str]:
    """The environment of an owner run of `command`."""
    if not password():
        raise _non_retryable(f"{command} needs {PASSWORD_VARIABLE} in the prune worker")
    return dict(os.environ) | {"SHISO_DB_USER": OWNER_ROLE, "SHISO_DB_PASSWORD": password()}
