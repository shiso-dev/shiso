from uuid import uuid4

from django.db import models

from base.tenancy.models import Project
from base.tracking import Trackable


def new_mark() -> str:
    return uuid4().hex


class Repository(Trackable, models.Model):
    """A Git repository that holds modules of one project. SHISO only reads it. Its private key is
    in the vault, under a name made from the id (`source.services.key_name`)."""

    class Use(models.TextChoices):
        MAIN = "main", "Main"
        SUBMODULE = "submodule", "Submodule"

    # What the last "Verify" found: tone, icon and words.
    STATES = {
        "new": ("neutral", "clock", "Not verified yet"),
        "works": ("success", "check", "Works"),
        "no_key": ("warning", "warning", "Has no key; make a new one"),
        "key_refused": ("danger", "cross", "Key refused; add it at the Git host"),
        "key_writes": ("danger", "cross", "Key can write; add a new one as read-only"),
        "write_unknown": ("danger", "cross", "Could not find out whether the key can write"),
        "not_found": ("danger", "cross", "Not found, or the key is not added there"),
        "private": ("danger", "cross", "Not found, or private: use git@host:path"),
        "host_unknown": ("warning", "warning", "Host key not confirmed"),
        "host_changed": ("danger", "cross", "Host key changed"),
        "certificate": ("danger", "cross", "Certificate of the Git host is not trusted"),
        "address": ("danger", "cross", "Address is not allowed or not known"),
        "unreachable": ("danger", "cross", "Git host not reachable"),
        "time": ("danger", "cross", "Git host took too long"),
        "redirect": ("danger", "cross", "Moved; use the new address"),
        "old_form": ("danger", "cross", "Git host only offers an outdated form of HTTPS"),
        "sha256": ("danger", "cross", "Uses SHA-256 numbers, which SHISO does not support"),
        "busy": ("danger", "cross", "Git was still busy with this repository; verify it again"),
        "number": ("danger", "cross", "More repositories than SHISO can keep apart (45,533)"),
        "size": ("danger", "cross", "Too large to fetch"),
        "answer": ("danger", "cross", "Has more branches than SHISO can read"),
        "branches": ("danger", "cross", "Too many branches"),
        "failed": ("danger", "cross", "Git could not read it"),
        "service": ("danger", "cross", "SHISO's Git service does not answer"),
    }
    # Only a person can go on from here; all else SHISO tries again by itself.
    NEEDS_PERSON = (
        "new", "no_key", "key_writes", "host_unknown", "host_changed", "redirect", "old_form",
        "sha256", "number",
    )  # fmt: skip
    status_look = {
        "state": STATES,
        "state_label": {words: (tone, icon) for tone, icon, words in STATES.values()},
    }

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="repositories")
    address = models.CharField(max_length=600)
    host = models.CharField(max_length=253, editable=False)
    path = models.CharField(max_length=500, editable=False)
    use = models.CharField(max_length=10, choices=Use.choices, default=Use.MAIN)
    allow_internal = models.BooleanField(default=False)
    public_key = models.CharField(max_length=200, blank=True, editable=False)
    host_key = models.CharField(max_length=2100, blank=True, editable=False)
    # What the host shows and nobody has confirmed yet.
    offered_host_key = models.CharField(max_length=2100, blank=True, editable=False)
    state = models.CharField(
        max_length=20,
        choices=[(key, look[2]) for key, look in STATES.items()],
        default="new",
        editable=False,
    )
    checked_at = models.DateTimeField(null=True, editable=False)
    # Lies in the Git service's copy too. A number can come back, for example after a restored
    # database; the mark cannot, so nobody ever reads the copy of another repository.
    mark = models.CharField(max_length=32, default=new_mark, editable=False)
    # The looks for new commits (`source/checking.py`).
    next_look_at = models.DateTimeField(null=True, editable=False, db_index=True)
    looking_until = models.DateTimeField(null=True, editable=False)  # one look at a time
    # When the host last said that the key cannot write; asked again after a day.
    write_asked_at = models.DateTimeField(null=True, editable=False)
    failures = models.PositiveIntegerField(default=0, editable=False)  # in a row
    reached_at = models.DateTimeField(null=True, editable=False)
    left_out = models.PositiveIntegerField(default=0, editable=False)  # branches SHISO cannot name
    read_digest = models.CharField(max_length=64, blank=True, editable=False)  # what was read last
    # The trigger link (`source/trigger_links.py`): the hash of its secret, never the secret.
    trigger_hash = models.CharField(max_length=64, null=True, unique=True, editable=False)  # noqa: DJ001
    trigger_created_at = models.DateTimeField(null=True, editable=False)
    trigger_used_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        verbose_name_plural = "repositories"
        constraints = [
            models.UniqueConstraint(
                fields=["project"],
                condition=models.Q(use="main"),
                name="repository_one_main_per_project",
                violation_error_message=(
                    "This project already has a main repository. Choose Submodule."
                ),
            ),
            models.UniqueConstraint(
                fields=["project", "host", "path"],
                name="repository_project_place_uniq",
                violation_error_message="This project already has this repository.",
            ),
        ]

    def __str__(self) -> str:
        return self.address
