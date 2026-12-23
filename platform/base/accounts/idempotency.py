"""One Idempotency-Key mechanism for every web route that creates or starts work (0133).

`@idempotent()` wraps a view method. Same user, same key, same request: the first response again
(status, body, headers), nothing run twice. Same key, different request: 409. The record and the
view's own writes share one transaction, so a failed request leaves no record and a retry runs it
again; two identical requests racing wait on the unique index and the loser replays the winner.
"""

import json
from collections.abc import Callable
from datetime import timedelta
from functools import partial, wraps
from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response

from base import retention
from base.accounts.models import IdempotencyRecord, User
from base.vault.crypto import cipher

MAX_KEY_LENGTH = 200
RETENTION = timedelta(hours=24)
CONFLICT = "This Idempotency-Key was used with a different request."
_SKIP_HEADERS = {"content-type", "content-length"}
Redraw = Callable[[Any], Any]


def _replay(record: IdempotencyRecord, redraw: Redraw | None) -> Response:
    saved = json.loads(cipher("idempotency").decrypt(record.payload.encode()))
    body = redraw(saved["body"]) if redraw else saved["body"]
    response = Response(body, status=saved["status"], headers=saved["headers"])
    response["Idempotent-Replayed"] = "true"
    return response


def _checked_key(key: str) -> None:
    if not key.strip() or len(key) > MAX_KEY_LENGTH:
        raise ValidationError({"idempotency_key": [f"1 to {MAX_KEY_LENGTH} characters."]})


def _request_digest(request: Request, canonical: Callable[[Any], Any] | None) -> str:
    data = canonical(request.data) if canonical else request.data
    canonical_request = {"m": request.method, "p": request.path, "d": data}
    # Keyed, not a plain hash: a request body can hold a secret, and a database dump must not let
    # anyone test guesses against it offline.
    text = json.dumps(canonical_request, sort_keys=True, default=str)
    return salted_hmac("shiso.idempotency.digest", text, algorithm="sha256").hexdigest()


def _replay_existing(
    user: User, key: str, digest: str, failure: IntegrityError, redraw: Redraw | None
) -> Response:
    """The key is taken: replay the first response, 409 if it was another request."""
    existing = IdempotencyRecord.objects.filter(user=user, key=key).first()
    if existing is None:  # some other integrity failure, not the key race
        raise failure
    if existing.request_hash != digest:
        from base.accounts.scoping import Conflict  # scoping imports this module

        raise Conflict(CONFLICT) from None
    return _replay(existing, redraw)


def _remember(record: IdempotencyRecord, response: Response, redraw: Redraw | None) -> None:
    """Keep a success for replay; anything else rolls back so a retry runs again."""
    if not 200 <= response.status_code < 300:
        transaction.set_rollback(True)
        return
    data = response.data["id"] if redraw else response.data
    rendered = JSONRenderer().render(data)  # b"" for a 204
    body = json.loads(rendered) if rendered else None  # the wire form
    headers = {k: v for k, v in response.headers.items() if k.lower() not in _SKIP_HEADERS}
    saved = {"status": response.status_code, "body": body, "headers": headers}
    record.payload = cipher("idempotency").encrypt(json.dumps(saved).encode()).decode()
    record.save(update_fields=["payload"])


def _write_denial(exc: BaseException) -> None:
    """The rollback took the denial's audit row with it; a denial must survive (0147).
    A view may translate the denial (WrongCode -> 400); the original is its context."""
    cause: BaseException | None = exc
    while cause is not None:
        if write := getattr(cause, "write_denial", None):
            write()
            return
        cause = cause.__context__


def _run_once(
    run: Callable[[], Response], user: User, key: str, digest: str, redraw: Redraw | None
) -> Response:
    with transaction.atomic():
        # Expired keys go first, so a stored secret never outlives RETENTION even when
        # `prune_idempotency_keys` is not scheduled, and an old key starts afresh.
        IdempotencyRecord.objects.filter(
            user=user, created_at__lt=timezone.now() - RETENTION
        ).delete()
        try:
            with transaction.atomic():  # savepoint: a unique violation keeps the outer one
                record = IdempotencyRecord.objects.create(user=user, key=key, request_hash=digest)
        except IntegrityError as failure:
            return _replay_existing(user, key, digest, failure, redraw)
        response = run()
        _remember(record, response, redraw)
        return response


def idempotent(
    *,
    required: bool = False,
    canonical: Callable[[Any], Any] | None = None,
    redraw: Callable[[Any, Any], Any] | None = None,
) -> Callable[[Callable[..., Response]], Callable[..., Response]]:
    """`required`: a missing key is a 400. `canonical(request.data)`: what makes two bodies the
    same request (default: the parsed body as it is). `redraw(view, id)`: only the `id` of the
    answer is kept, and a repeat gets this record as it is now, so nothing of it outlives it."""

    def decorate(view: Callable[..., Response]) -> Callable[..., Response]:
        @wraps(view)
        def wrapper(self: Any, request: Request, *args: Any, **kwargs: Any) -> Response:
            key = request.headers.get("Idempotency-Key")
            if key is None and not required:
                return view(self, request, *args, **kwargs)
            key = key or ""
            _checked_key(key)
            digest = _request_digest(request, canonical)
            user: User = request.user  # type: ignore[assignment]
            again = partial(redraw, self) if redraw else None
            try:
                return _run_once(
                    lambda: view(self, request, *args, **kwargs), user, key, digest, again
                )
            except Exception as exc:
                _write_denial(exc)
                raise

        wrapper.idempotent = True  # type: ignore[attr-defined]
        return wrapper

    return decorate


def prune(*, batch_size: int = retention.BATCH_SIZE, dry_run: bool = False, now: Any = None) -> int:
    """Delete records older than RETENTION (with `dry_run` only count them). Returns how many."""
    cutoff = (now or timezone.now()) - RETENTION
    old = IdempotencyRecord.objects.filter(created_at__lt=cutoff)
    return old.count() if dry_run else retention.delete_in_batches(old, batch_size)
