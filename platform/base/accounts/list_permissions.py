"""The list gate for metadata and read aggregations; never audits a denial."""

from typing import Any

from rest_framework.request import Request, clone_request


def may_use_list(request: Request, view_class: Any, method: str = "GET") -> bool:
    if not request.user.is_authenticated:
        return False
    if view_class is None:
        return True
    # a model's routes take no POST where nothing is created, whatever methods the class has
    api = getattr(view_class, "api", None)
    if method == "POST" and api and (api.read_only or not api.creates):
        return False
    if request.method != method:
        original = request
        request = clone_request(request, method)
        # Authority belongs to the person, not to the probed HTTP method.
        if (authority := getattr(original, "authority", None)) is not None:
            request.authority = authority  # type: ignore[attr-defined]
    view = view_class(
        request=request, kwargs={}, detail=False, action="list" if method == "GET" else "create"
    )
    if method == "POST" and not (hasattr(view, "create") or hasattr(view, "post")):
        return False
    return all(permission.allows(request, view) for permission in view.get_permissions())


def may_read(request: Request, view_class: Any) -> bool:
    """Do the access rows give this person read on the list's model? (Odoo: no read, no list.)"""
    from base.accounts.scoping import authority_of
    from base.view_engine import access

    if not request.user.is_authenticated:
        return False
    api = getattr(view_class, "api", None)
    return api is None or access.load().refusal(api.model, "read", authority_of(request)) is None


def list_view(request: Request, cls: Any) -> Any:
    """A list view of `cls` for this caller, or None when they may not open that list."""
    view = cls(request=request, kwargs={}, action="list")
    return view if may_read(request, cls) else None
