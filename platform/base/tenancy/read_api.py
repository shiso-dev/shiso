"""Project card presentation counts only the caller's readable environments."""

from collections import defaultdict

from rest_framework.request import Request

from base.accounts.authority import visible_environments
from base.accounts.scoping import authority_of
from base.inheritance import compute


def project_summaries(request: Request, project_ids: list[int]) -> dict[int, list[str]]:
    rows = list(visible_environments(authority_of(request)).filter(project_id__in=project_ids))
    observed = compute(rows, request, "observation")["observation"]
    result: dict[int, list[str]] = defaultdict(list)
    for env in rows:
        result[env.project_id].append(observed[env.pk]["freshness"])
    return result
