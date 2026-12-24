"""What every activity needs: `_db` around it, an error that Temporal does not try again, and a sign
of life while it works for long."""

import functools
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import copy_context
from threading import Event, Thread

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import close_old_connections
from temporalio import activity
from temporalio.exceptions import ApplicationError

from base.runner.names import NON_RETRYABLE

logger = logging.getLogger(__name__)
BEAT_SECONDS = 10.0  # Temporal starts the work again after a minute without a sign of life


def _non_retryable(message: str) -> ApplicationError:
    return ApplicationError(message, type=NON_RETRYABLE, non_retryable=True)


def _db[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    @functools.wraps(fn)
    def inner(*args: P.args, **kwargs: P.kwargs) -> R:
        close_old_connections()
        try:
            return fn(*args, **kwargs)
        except (ValidationError, PermissionDenied, ObjectDoesNotExist) as exc:
            raise _non_retryable(f"{type(exc).__name__}: {exc}") from exc
        finally:
            close_old_connections()

    return inner


@contextmanager
def sign_of_life() -> Iterator[None]:
    """Tell Temporal every few seconds that the work still goes on. The work holds this thread,
    so a second one does it."""
    if not activity.in_activity():
        yield
        return
    ended = Event()

    def report() -> None:
        while not ended.wait(BEAT_SECONDS):
            try:
                activity.heartbeat()
            except Exception:  # the worker was busy; silence for good would start a second run
                logger.warning("A sign of life was not sent", exc_info=True)

    thread = Thread(target=copy_context().run, args=(report,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        ended.set()
        thread.join()
