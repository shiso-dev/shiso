"""A module's description page, served on routes of their own with a policy that keeps it harmless.

The page is the module author's HTML, so it is never put into the app's page. The Modules form
shows it in an `iframe` with `sandbox`, and the response says the same itself: the `sandbox`
directive with `allow-same-origin` only, so no script, no form, no popup and no navigation of the
app. That one token is there because an opaque origin would send no session cookie with the page's
own image and style requests (they would be refused), and without script nothing can use the
origin. `default-src 'none'` loads nothing from anywhere. Images and style sheets load only from
the page's own route family, `/api/v1/modules/<name>/description/<file>`, which serves the image
and style files of the module's `static/description/` folder and nothing else.
"""

from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.urls import reverse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.request import Request
from rest_framework.views import APIView

from base.accounts.api import IsAdministrator
from base.modules.models import Module
from base.modules.sync import DESCRIPTION

NO_PAGE = "<p>This module has no description page.</p>"
FILE_TYPES = {  # the only files the route serves, by extension
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".css": "text/css",
}


def policy(request: HttpRequest, name: str, own_files: bool) -> str:
    here = request.build_absolute_uri(reverse("api-module-description", args=[name]))
    files = f" {here}" if own_files else ""
    return (
        "sandbox allow-same-origin; default-src 'none'; "
        f"style-src 'unsafe-inline'{files}; img-src data:{files}; font-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
    )


def harden[R: HttpResponseBase](response: R, content: str) -> R:
    response["X-Frame-Options"] = "SAMEORIGIN"  # Django's middleware would send DENY
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    response["Content-Security-Policy"] = content
    return response


def description_folder(name: str) -> Path:
    module = next((m for m in settings.SHISO_FOUND_MODULES if m.name == name), None)
    if module is None or not Module.objects.filter(name=name).exists():
        raise Http404
    return (module.path / DESCRIPTION).parent


def file_in(folder: Path, relative: str) -> Path:
    """The file, or 404: a type that is not an image or style sheet, or a path that leaves the
    folder (`..`, an absolute path, a link to elsewhere), is never served."""
    suffix = Path(relative).suffix.lower()
    try:
        found = (folder / relative).resolve()
        if (
            suffix not in FILE_TYPES
            or not found.is_relative_to(folder.resolve())
            or not found.is_file()
        ):
            raise Http404
    except (OSError, ValueError, RuntimeError):  # zero byte, long name, loop of links
        raise Http404 from None
    return found


class ModuleDescriptionView(APIView):
    permission_classes = [IsAdministrator]

    @extend_schema(responses={(200, "text/html"): OpenApiTypes.STR})
    def get(self, request: Request, name: str) -> HttpResponse:
        row = Module.objects.filter(name=name).first()
        if row is None:
            raise Http404
        page = HttpResponse(row.description or NO_PAGE, content_type="text/html; charset=utf-8")
        return harden(page, policy(request, name, own_files=True))


class ModuleDescriptionFileView(APIView):
    permission_classes = [IsAdministrator]

    @extend_schema(
        operation_id="modules_description_file_retrieve",
        responses={(200, "application/octet-stream"): OpenApiTypes.BINARY},
    )
    def get(self, request: Request, name: str, file: str) -> HttpResponseBase:
        found = file_in(description_folder(name), file)
        kind = FILE_TYPES[found.suffix.lower()]
        response = FileResponse(found.open("rb"), content_type=kind)
        return harden(response, policy(request, name, own_files=False))
