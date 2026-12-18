"""Recording one unhandled 500 (decision 0132): an unguessable ID, a log line under that ID and one
`audit_servererror` row of scrubbed text. Used by `shiso.server_errors` (handler500) and by the
agent exception handler, which turns a view bug into the contract's JSON before handler500 sees it.
"""

import logging
import secrets
import traceback

from django.conf import settings
from django.db import connections
from django.http import HttpRequest
from django.utils import timezone
from rest_framework.request import Request

from base.audit.models import ServerError
from base.audit.redaction import scrub_error_text

logger = logging.getLogger(__name__)

MAX_TRACEBACK = 20000  # the end is kept: it names the exception


def _new_error(
    request: HttpRequest | Request, exc: BaseException, user_id: int | None
) -> ServerError:
    # format_exception only: never frame locals, headers or the body.
    text = "".join(traceback.format_exception(exc))
    return ServerError(
        error_id=secrets.token_urlsafe(16),
        occurred_at=timezone.now(),
        user_id=user_id,
        method=request.method or "",
        path=scrub_error_text(request.get_full_path())[:500],
        version=settings.SPECTACULAR_SETTINGS["VERSION"],
        exception_type=f"{type(exc).__module__}.{type(exc).__qualname__}"[:200],
        message=scrub_error_text(str(exc))[:2000],
        traceback=scrub_error_text(text)[-MAX_TRACEBACK:],
    )


def _store(error: ServerError) -> None:
    """Insert on a connection of its own: the request's may be inside a broken transaction, and
    the failure being recorded may well be a database one (then only the log has it)."""
    conn = connections.create_connection("default")
    try:
        conn.set_autocommit(True)
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO audit_servererror (error_id, occurred_at, user_id, method, path,"
                " status, version, exception_type, message, traceback)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    error.error_id, error.occurred_at, error.user_id, error.method, error.path,
                    error.status, error.version, error.exception_type, error.message,
                    error.traceback,
                ],
            )  # fmt: skip
    finally:
        conn.close()


def record(
    request: HttpRequest | Request, exc: BaseException, user_id: int | None = None
) -> ServerError | None:
    """Log and store `exc`. Never raises; returns None only if the error could not even be built."""
    try:
        error = _new_error(request, exc, user_id)
    except Exception as failure:
        logger.error("Could not describe a server error: %s", scrub_error_text(repr(failure)))
        return None
    # The scrubbed traceback goes to the log under the ID; the raw exception is not logged here.
    logger.error("Unhandled exception, error id %s\n%s", error.error_id, error.traceback)
    try:
        _store(error)
    except Exception as failure:  # e.g. the database is down: the log line above is the record
        logger.error("Could not store server error %s: %s", error.error_id, type(failure).__name__)
    return error
