"""What happens to a repository: its key, its Git host, and the question whether it works."""

import base64
import hashlib
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction
from django.utils import timezone

from base.audit import services as audit
from base.configuration import declarations
from base.configuration.values import settings_value
from base.tracking import track
from base.vault import services as vault
from base.vault.models import Secret
from source import git_client, reading
from source.addresses import AddressRefused, ip_of, parse, place
from source.git_client import Branches, GitServiceError, Remote
from source.git_service.rules import Address
from source.models import ForgottenCopy, Repository
from source.models.repository import new_mark

Actor = AbstractBaseUser | None
VERIFY_SECONDS = 60  # for each question to the host: a person waits for the answer
FORGET_SECONDS, FORGET_ALL_SECONDS = 60, 120  # one copy, and one run
# Published by the hosts themselves (docs.github.com, docs.gitlab.com, bitbucket.org/site/ssh).
KNOWN_HOSTS = {
    "github.com": "ssh-ed25519 "
    "AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl",
    "gitlab.com": "ssh-ed25519 "
    "AAAAC3NzaC1lZDI1NTE5AAAAIAfuCHKVTjquxvt6CM6tdG4SLp1Btn/nOeHHE5UOzRdf",
    "bitbucket.org": "ssh-ed25519 "
    "AAAAC3NzaC1lZDI1NTE5AAAAIIazEu89wgQZ4bqs3d63QSMzYVa0MuJ2e2gKTKqu+UUO",
}


def key_name(pk: int) -> str:
    return f"{vault.RESERVED}source.repository.{pk}"


def fingerprint(key: str) -> str:
    """As `ssh-keygen -l` and the Git hosts' own pages write it."""
    if not key:
        return ""
    digest = hashlib.sha256(base64.b64decode(key.split(" ")[1] + "==")).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def _known_host(address: Address) -> str:
    return KNOWN_HOSTS.get(address.host, "") if address.ssh and address.port == 22 else ""


def add(actor: Actor, repository: Repository) -> None:
    """Save a new repository. One that is read over SSH gets its own key pair."""
    address = parse(repository.address)
    repository.host, repository.path = place(address)
    repository.host_key = _known_host(address)
    with transaction.atomic():
        repository.save()
        track(repository, actor)
        if address.ssh:
            new_key(actor, repository)
        reading.ask_again(repository.project_id)


def move(actor: Actor, repository: Repository) -> None:
    """The address has changed: whatever belonged to the old one goes, before anything can reach
    the new one with it. A new key is a person's decision."""
    address = parse(repository.address)
    repository.host, repository.path = place(address)
    repository.host_key = _known_host(address)
    repository.offered_host_key = repository.public_key = ""
    repository.state, repository.checked_at = "no_key" if address.ssh else "new", None
    repository.mark = new_mark()  # the copy of what was there is not this one's
    _remove_key(actor, repository)
    reading.ask_again(repository.project_id, gone=True)


def _remove_key(actor: Actor, repository: Repository) -> None:
    for secret in Secret.objects.filter(name=key_name(repository.pk)):
        vault.remove(actor, secret)


def _public_half(private: str) -> str:
    public = serialization.load_ssh_private_key(private.encode(), None).public_key()
    line = public.public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
    return f"{line.decode()} shiso"


def new_key(actor: Actor, repository: Repository) -> None:
    private = (
        Ed25519PrivateKey.generate()
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
        .decode()
    )
    with transaction.atomic():
        vault.store(actor, key_name(repository.pk), private, "Reads one Git repository")
        repository.public_key = _public_half(private)
        repository.state, repository.checked_at = "new", None
        repository.save(update_fields=["public_key", "state", "checked_at"])


def confirm_host(repository: Repository) -> None:
    repository.host_key, repository.offered_host_key = repository.offered_host_key, ""
    repository.state, repository.checked_at = "new", None
    repository.save(update_fields=["host_key", "offered_host_key", "state", "checked_at"])


def remove(actor: Actor, repository: Repository) -> None:
    with transaction.atomic():
        audit.record(actor, "repository.deleted", repository)
        _remove_key(actor, repository)
        until = {"until": repository.looking_until, "client": repository.project.client_id}
        ForgottenCopy.objects.update_or_create(repository=repository.pk, defaults=until)
        repository.delete()
        reading.ask_again(repository.project_id, gone=True)


def forget_copies() -> int:
    """Remove the copies of deleted repositories; returns how many are still to do. One that fails
    is tried again with the next run."""
    end = time.monotonic() + FORGET_ALL_SECONDS
    for waiting in ForgottenCopy.objects.order_by("pk"):
        try:
            if time.monotonic() > end:
                break
            git_client.forget(settings.SHISO_GIT_SERVICE, waiting.pk, FORGET_SECONDS)
        except GitServiceError as error:
            if error.reason == "service":  # it answers nobody now
                break
            if error.reason != "number":  # beyond the last one there never was a copy
                continue
        if waiting.until is None or waiting.until <= timezone.now():
            waiting.delete()
    return ForgottenCopy.objects.count()


def verify(pk: int) -> str | None:
    """Ask the Git host, and write down what came out: one of `Repository.STATES`. None when the
    answer does not count."""
    repository = Repository.objects.get(pk=pk)
    state, offered = ask(repository)
    now = timezone.now()
    reached = {"reached_at": now, "write_asked_at": now} if state == "works" else {}
    # An answer counts only for what was asked: someone may have changed it meanwhile.
    written = Repository.objects.filter(
        pk=pk,
        address=repository.address,
        public_key=repository.public_key,
        host_key=repository.host_key,
        allow_internal=repository.allow_internal,
    ).update(
        state=state,
        offered_host_key=offered,
        checked_at=now,
        next_look_at=now,
        failures=0,
        **reached,
    )
    return state if written else None


def ask(repository: Repository) -> tuple[str, str]:
    """The state, and the host's key when a person has to look at it."""
    if repository.state == "key_writes":  # until there is a new key, this one is not used
        return "key_writes", ""
    try:
        address = parse(repository.address)
        if address.ssh and not repository.public_key:
            return "no_key", ""
        ip = ip_of(address, allow_internal=repository.allow_internal)
    except AddressRefused:
        return "address", ""
    try:
        if address.ssh and not repository.host_key:
            return "host_unknown", _shown(repository, ip)
        return _read_only(repository, address, ip), ""
    except GitServiceError as error:
        if error.reason == "host_unknown" and address.ssh:
            return "host_changed", _shown_or_none(repository, ip)
        return state_of(error, address), ""


def state_of(error: GitServiceError, address: Address) -> str:
    """Over HTTPS there is no key and nothing to confirm, so the same reasons read differently."""
    reason = error.reason
    if not address.ssh:
        reason = {"not_found": "private", "host_unknown": "certificate"}.get(reason, reason)
    return reason if reason in Repository.STATES else "failed"


def remote_of(repository: Repository) -> Remote | None:
    """Where to read a repository that works, with its key; None when it has no key any more."""
    address = parse(repository.address)
    ip = ip_of(address, allow_internal=repository.allow_internal)
    if not address.ssh:
        return Remote(repository.address, ip, project=repository.project_id)
    secret = Secret.objects.filter(name=key_name(repository.pk))
    if not secret.exists():
        return None
    key = vault.get(key_name(repository.pk))
    if _public_half(key) != repository.public_key:
        return None
    return Remote(repository.address, ip, repository.host_key, key, repository.project_id)


def _shown(repository: Repository, ip: str) -> str:
    return git_client.host_key(
        settings.SHISO_GIT_SERVICE, repository.pk, repository.address, ip, VERIFY_SECONDS
    )


def _shown_or_none(repository: Repository, ip: str) -> str:
    try:
        return _shown(repository, ip)
    except GitServiceError:
        return ""


def raise_limit(key: str) -> str:
    """What to do about a limit of the settings, for a person who may not open their pages."""
    return f"ask an administrator to raise {declarations.installed()[key].label} in Settings."


def limit_reached(repository: Repository) -> str | None:
    """For a state that a limit of the settings caused: the value in force, and what to do."""
    if repository.state == "size":
        key = "source.largest_repository_gb"
        most = int(settings_value(key, repository.project))
        return f"The maximum is {most:,} GB. Make the repository smaller, or {raise_limit(key)}"
    if repository.state == "branches":
        key = "source.most_branches"
        return (
            f"The maximum is {int(settings_value(key)):,} branches. Delete branches at the Git "
            f"host, or {raise_limit(key)}"
        )
    return None


def too_many_branches(listed: Branches) -> bool:
    return len(listed.commits) + listed.left_out > int(settings_value("source.most_branches"))


def _read_only(repository: Repository, address: Address, ip: str) -> str:
    """Whether the repository can be read, with a key that can do nothing else, and is not too
    large in branches."""
    service = settings.SHISO_GIT_SERVICE
    if not address.ssh:
        remote = Remote(repository.address, ip)
        listed = git_client.branches(service, repository.pk, remote, VERIFY_SECONDS)
        return "branches" if too_many_branches(listed) else "works"
    try:
        key = vault.get(key_name(repository.pk))
    except Secret.DoesNotExist:
        return "no_key"
    if _public_half(key) != repository.public_key:
        return "new"  # replaced since the row was read, perhaps for another address
    remote = Remote(repository.address, ip, repository.host_key, key)
    listed = git_client.branches(service, repository.pk, remote, VERIFY_SECONDS)
    try:
        if git_client.can_write(service, repository.pk, remote, VERIFY_SECONDS):
            return "key_writes"
    except GitServiceError:
        return "write_unknown"
    return "branches" if too_many_branches(listed) else "works"
