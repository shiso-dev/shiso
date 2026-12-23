"""What every activity needs: `_db` around it, and an error that Temporal does not try again."""

import functools
from collections.abc import Callable

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import close_old_connections
from temporalio.exceptions import ApplicationError

from base.runner.names import NON_RETRYABLE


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
