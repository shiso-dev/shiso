"""Helpers moved out of test_leases.py (MOD1 part 4b)."""

import threading
from collections.abc import Callable
from typing import Any

from django.db import connection


def race(*calls: Callable[[], Any]) -> list[tuple[str, Any]]:
    """Run each callable in its own thread and connection, released together by a barrier.

    Returns one ("ok", value) or ("err", exception) per call, in order.
    """
    barrier = threading.Barrier(len(calls))
    out: list[tuple[str, Any]] = [("", None)] * len(calls)

    def run(i: int, call: Callable[[], Any]) -> None:
        barrier.wait()
        try:
            out[i] = ("ok", call())
        except Exception as exc:  # reported to the test
            out[i] = ("err", exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out
