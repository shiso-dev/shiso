"""The hooks by which a write reaches the record's chatter: who made it, for the tracked changes,
and a line for what is not a field of the record (access given, a token issued).

A model that carries a chatter has `Trackable` in its bases; `track_changes` does nothing until the
`mail` module overrides it by inheritance (decision 0163), so `base` never names `mail`. A write
path calls `track(instance, actor)` right after it saves, with the person who acts, or None for the
system (the same convention as `audit.record`). A path that changes a record names the person before
the save too, in `audit_actor`, because the save may write audit rows, which are never changed.
"""

from typing import Any


class Trackable:
    # Who makes the next save, for what the save itself audits; a save from code is SHISO's own.
    audit_actor: Any = None

    def track_changes(self, actor: Any) -> None:
        """No-op here; `mail` writes the tracked changes of the last saves under `actor`."""

    def log_line(self, actor: Any, text: str) -> None:
        """No-op here; `mail` writes `text` into the record's history under `actor`."""


def track(instance: Any, actor: Any) -> None:
    """Tell `instance` who made its last save; nothing for a model that has no chatter."""
    if isinstance(instance, Trackable):
        instance.audit_actor = None
        instance.track_changes(actor)


def log(instance: Any, actor: Any, text: str) -> None:
    """One line in the history of `instance`, as `track` names the actor; nothing without a
    chatter."""
    if isinstance(instance, Trackable):
        instance.log_line(actor, text)
