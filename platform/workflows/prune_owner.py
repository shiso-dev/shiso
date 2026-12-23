"""The credentials of the `as_owner` prune jobs (decisions 0171 point 6 and 0182 point 3): the
database role `shiso_prune`, which may only delete rows past their keep period.

Only the prune worker (`prune_worker.py`) loads this module. Nothing here or there holds the schema
owner's password.
"""

import os

from django.conf import settings

from workflows.activities import _non_retryable
from workflows.prune_activities import OWNER_ENV_PREFIX

PASSWORD_VARIABLE = "SHISO_PRUNE_DB_PASSWORD"


def password() -> str:
    """The variable, or what the settings read from the file its `_FILE` form names."""
    return os.environ.get(PASSWORD_VARIABLE, "") or str(
        settings.DATABASES.get("prune", {}).get("PASSWORD", "")
    )


def environment(command: str) -> dict[str, str]:
    """The environment of an `as_owner` run of `command`."""
    if not password():
        raise _non_retryable(f"{command} needs {PASSWORD_VARIABLE} in the prune worker")
    return {k: v for k, v in os.environ.items() if not k.startswith(OWNER_ENV_PREFIX)}
