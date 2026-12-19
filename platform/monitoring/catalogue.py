"""Where a value sits in a sample row: read from the `Metric` records, never named in code.

A host row has one position per host metric. An environment row has `SLOTS` probe slots, each as
wide as the probe metrics of the layout, one after the other. The platform row has one."""

from collections.abc import Sequence

from monitoring.models import Metric
from monitoring.models.metric import SubjectKind

LAYOUT = (
    1  # the layout new rows are written in; old rows keep theirs (read through `Metric.layout`)
)


def positions(kind: SubjectKind, layout: int = LAYOUT) -> dict[str, int]:
    """Key to position for the metrics of one subject kind, retired ones included."""
    return dict(
        Metric.objects.filter(subject_kind=kind, layout=layout).values_list("key", "position")
    )


def width(kind: SubjectKind, layout: int = LAYOUT) -> int:
    """Positions one slot (or one host or platform row) takes."""
    return max(positions(kind, layout).values(), default=-1) + 1


def at(row: Sequence[float | None] | None, position: int) -> float | None:
    """A position beyond an old row's length is NULL: old rows need no rewrite when a metric is
    added."""
    return row[position] if row is not None and position < len(row) else None
