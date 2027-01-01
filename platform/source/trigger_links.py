"""The trigger link of a repository: a secret address that a Git host or a script calls after a
push, and SHISO looks for new commits at once. The secret is shown once; the link's own record keeps
its hash, and the answer that showed it can stay, encrypted, for up to 24 hours. It stands in the
address, so it has the form of SHISO's tokens, which no log or error record shows.
"""

import logging
import secrets
from contextlib import suppress
from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone

from base.accounts.models import User
from base.accounts.models.common import hash_token, new_token
from base.accounts.scoping import Conflict
from base.accounts.services import system_actor
from fleet.operations.models import Operation
from source.models import Repository
from source.operations import FETCH, start

PATH = "api/v1/hooks/git"
USED_EVERY = timedelta(minutes=1)  # "Last used" is written at most this often
# fetches of one link; enough for pushes, and kind to the database and the Git host
MOST_AN_HOUR = 12
logger = logging.getLogger(__name__)


def create(repository: Repository) -> str:
    """A new link, which ends the one before. The caller holds the row."""
    secret = new_token(secrets.token_hex(4))
    _store(repository, hash_token(secret))
    return f"{settings.SHISO_BASE_URL}/{PATH}/{secret}"


def remove(repository: Repository) -> None:
    _store(repository, None)


def _store(repository: Repository, digest: str | None) -> None:
    repository.trigger_hash = digest
    repository.trigger_created_at = timezone.now() if digest else None
    repository.trigger_used_at = None
    repository.save(update_fields=["trigger_hash", "trigger_created_at", "trigger_used_at"])


def follow(secret: str) -> bool:
    """What "Fetch now" does, with no person. False when no repository has this link. When no fetch
    starts now (one waits or runs, a limit is reached, the repository is held, or a person has to
    look at it first) the call still counts: the scheduled look finds the push."""
    with transaction.atomic():
        live = Repository.objects.filter(
            trigger_hash=hash_token(secret), project__client__is_active=True
        )
        # no waiting: of two calls at once, the one that holds the row starts the fetch
        repository = live.select_for_update(of=("self",), skip_locked=True).first()
        if repository is None:
            return live.exists()
        _used(repository)
        actor = system_actor()
        if _started_this_hour(actor, repository) < MOST_AN_HOUR:
            with suppress(Conflict):
                start(actor, FETCH, repository)
    return True


def _started_this_hour(actor: User, repository: Repository) -> int:
    return Operation.objects.filter(
        action_type=FETCH,
        principal=actor,
        created_at__gt=timezone.now() - timedelta(hours=1),
        plan_revisions__content__arguments__repository=repository.pk,
    ).count()


def _used(repository: Repository) -> None:
    now = timezone.now()
    long_ago = Q(trigger_used_at=None) | Q(trigger_used_at__lte=now - USED_EVERY)
    try:
        with transaction.atomic():
            Repository.objects.filter(long_ago, pk=repository.pk).update(trigger_used_at=now)
    except DatabaseError as error:  # the caller's push matters more than the time on the page
        logger.warning("Could not note the use of a trigger link: %s", type(error).__name__)
