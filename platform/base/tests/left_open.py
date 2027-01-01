"""Database connections that a thread ended without giving back. The pool counts such a one as in
use for the rest of the process, and after enough of them no later test gets a connection."""

import os
import threading
from typing import Any

from django.db.backends.signals import connection_created

_opened: dict[Any, tuple[threading.Thread, str]] = {}


def _note(connection: Any, **kwargs: Any) -> None:
    test = os.environ.get("PYTEST_CURRENT_TEST", "").rsplit(" ", 1)[0]
    _opened[connection] = (threading.current_thread(), test)


connection_created.connect(_note)


def left_open() -> list[str]:
    """Who left one open. Each is told once and closed here, so that no later test fails for it."""
    told = []
    for wrapper, (thread, test) in list(_opened.items()):
        if wrapper.connection is not None:
            if thread.is_alive():
                continue
            wrapper.inc_thread_sharing()
            wrapper.close()
            told.append(f"thread {thread.name!r}, connected in {test}")
        _opened.pop(wrapper, None)
    return told
