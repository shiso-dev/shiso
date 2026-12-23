"""A resource has no page of its own: /resources/<id> opens its server workspace (0127)."""

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.views.decorators.http import require_safe

from base.accounts import permission_keys
from base.accounts.authority import AuthorityContext
from base.view_engine.shell import shell
from discovery import visibility, workspace
from fleet.permission_keys import DISCOVER_HOSTS


@require_safe
@login_required
def resource_redirect(request: HttpRequest, pk: int) -> HttpResponse:
    ctx = AuthorityContext.for_user(request.user, permission_keys.VIEW_INVENTORY)
    resource = visibility.visible_resources(ctx).select_related("environment").filter(pk=pk).first()
    project = resource.environment.project_id if resource and resource.environment else None
    route = resource and workspace.resource_route(
        resource, servers=ctx.holds(DISCOVER_HOSTS, "all"), project=project
    )
    # Out of scope looks like any unknown address: the application's own not-found page.
    return HttpResponseRedirect(route) if route else shell(request)
