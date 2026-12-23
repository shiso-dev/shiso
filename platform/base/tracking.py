"""The one hook by which a write names who made it, for the chatter's tracked changes.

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


def track(instance: Any, actor: Any) -> None:
    """Tell `instance` who made its last save; nothing for a model that has no chatter."""
    if isinstance(instance, Trackable):
        instance.audit_actor = None
        instance.track_changes(actor)
