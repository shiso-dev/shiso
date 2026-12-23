"""Project card presentation counts only the caller's readable environments."""

from collections import defaultdict

from rest_framework.request import Request

from base.accounts.authority import visible_environments
from base.accounts.scoping import authority_of
from base.tenancy.models import Environment


def project_summaries(request: Request, project_ids: list[int]) -> dict[int, list[str | None]]:
    """One entry for each environment of a project: its status, or None when no module knows it."""
    rows = list(visible_environments(authority_of(request)).filter(project_id__in=project_ids))
    statuses = Environment.statuses(rows, request)
    result: dict[int, list[str | None]] = defaultdict(list)
    for env in rows:
        result[env.project_id].append(statuses.get(env.pk))
    return result
