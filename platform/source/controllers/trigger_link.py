"""The public address of a trigger link. No session and no CSRF token: the secret in the address is
the whole right, and it allows one thing, a look for new commits. The body is never read."""

from allauth.core.internal import ratelimit
from django.http import Http404, HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt

from base.http import Controller, route, unread_body
from source import trigger_links

LIMIT = {"trigger_link": "300/m/ip"}  # calls from one address


@csrf_exempt
@unread_body
def follow(request: HttpRequest, secret: str) -> HttpResponse:
    """202 for a right link. All else is the answer of a page that does not exist, so nothing tells
    whether a repository does."""
    if request.method != "POST":
        raise Http404
    # Counted before the database is asked for the secret.
    if not ratelimit.consume(request, app="source", action="trigger_link", config=LIMIT):
        return HttpResponse(status=429)
    if not trigger_links.follow(secret):
        raise Http404
    return HttpResponse(status=202)


class TriggerLink(Controller):
    # written out: who reads a module before it is installed sees the address (`trigger_links.PATH`)
    trigger_link = route("api/v1/hooks/git/<str:secret>", name="trigger_link", view=follow)
