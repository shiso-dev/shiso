"""Controllers: where a module declares the routes that are not model data.

A module puts `Controller` subclasses in its `controllers` package. Another module extends one by
subclassing it and overriding a route method by name, as Odoo does (`auth_totp` extends `web`'s
`Home`); `@route()` with no arguments keeps the parent's path and options. `shiso.controllers`
builds the URL patterns and chains overrides (decision 0160).
"""

from collections.abc import Callable, Iterable
from typing import Any, TypeVar, overload

from django.core.exceptions import ImproperlyConfigured
from django.views.decorators.http import require_http_methods

NO_SESSION = "no_session"
# The largest body an agent may send, and with it the most the async process reads of any request.
MAX_BODY_BYTES = 256 * 1024
# A view class that sets this to True takes a multipart form over Django's
# DATA_UPLOAD_MAX_MEMORY_SIZE, and limits its files itself.
LARGE_FORM = "takes_large_form"
# A view function marked `unread_body` never reads the body, so none is refused for its size.
UNREAD_BODY = "never_reads_body"


def no_session[T: Callable[..., Any]](view: T) -> T:
    """Mark a function view as outside session checks (timeout, MFA enrolment), as Odoo's
    `auth=` does per route. A class view (DRF or plain Django) sets the class attribute
    `no_session = True`."""
    setattr(view, NO_SESSION, True)
    return view


def unread_body[T: Callable[..., Any]](view: T) -> T:
    """Mark a function view that never reads the body: a call from another machine whose body says
    nothing SHISO needs, such as a push of a Git host."""
    setattr(view, UNREAD_BODY, True)
    return view


class Route:
    """One URL. Used as a decorator on a method (`self, request, **url_kwargs`), or given a ready
    `view=` (a function or `X.as_view()`) so decorators and CSRF settings on it are kept."""

    def __init__(
        self,
        path: str,
        name: str | None,
        methods: Iterable[str] | None,
        kwargs: dict[str, Any] | None,
        regex: bool,
        view: Callable[..., Any] | None,
        func: Callable[..., Any] | None = None,
    ) -> None:
        self.path, self.name, self.kwargs, self.regex = path, name, kwargs, regex
        self.methods = tuple(methods) if methods else None
        self.view, self.func = view, func
        self.owner: type | None = None
        self.inherit = False  # `@route()` with no arguments: take it all from the parent's

    def __set_name__(self, owner: type, attr: str) -> None:
        self.owner = owner

    def __get__(self, instance: Any, owner: type | None = None) -> Any:
        if instance is None:
            return self
        return self.view or self.func.__get__(instance)  # type: ignore[union-attr]

    def view_for(self, instance: "Controller") -> Callable[..., Any]:
        view: Callable[..., Any] = self.__get__(instance)
        return require_http_methods(self.methods)(view) if self.methods else view


F = TypeVar("F", bound=Callable[..., Any])


@overload
def route() -> Callable[[F], F]: ...
@overload
def route(
    path: str,
    *,
    name: str | None = ...,
    methods: Iterable[str] | None = ...,
    kwargs: dict[str, Any] | None = ...,
    regex: bool = ...,
) -> Callable[[F], F]: ...
@overload
def route(
    path: str,
    *,
    name: str | None = ...,
    methods: Iterable[str] | None = ...,
    kwargs: dict[str, Any] | None = ...,
    regex: bool = ...,
    view: Callable[..., Any],
) -> Route: ...
def route(
    path: str | None = None,
    *,
    name: str | None = None,
    methods: Iterable[str] | None = None,
    kwargs: dict[str, Any] | None = None,
    regex: bool = False,
    view: Callable[..., Any] | None = None,
) -> Any:
    """`@route("a/<int:pk>", name="a")` on a method, or `x = route("a", view=ready_view)`.

    The decorator form is typed as returning the method itself: at class level it is a `Route`,
    but a method call (`super().login(request)`) runs the method. `@route()` on an override takes
    the same-named parent route's path, name, methods, kwargs and regex."""
    if path is None:

        def inherit(func: Callable[..., Any]) -> Route:
            found = Route("", None, None, None, False, None, func)
            found.inherit = True
            return found

        return inherit
    if view is not None:
        return Route(path, name, methods, kwargs, regex, view)
    return lambda func: Route(path, name, methods, kwargs, regex, None, func)


class Controller:
    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for attr, found in vars(cls).items():
            if not isinstance(found, Route) or not found.inherit:
                continue
            parent = next(
                (r for k in cls.__mro__[1:] if isinstance(r := vars(k).get(attr), Route)), None
            )
            if parent is None:
                raise ImproperlyConfigured(
                    f"{cls.__name__}.{attr} is @route() with no arguments, but no parent class "
                    "has a route of that name to inherit"
                )
            found.path, found.name, found.regex = parent.path, parent.name, parent.regex
            found.kwargs, found.methods = parent.kwargs, parent.methods
            found.inherit = False

    @classmethod
    def routes(cls) -> dict[str, Route]:
        """Route attributes by name: the parents' first, a subclass's override in place."""
        found: dict[str, Route] = {}
        for klass in reversed(cls.__mro__):
            found.update({a: v for a, v in vars(klass).items() if isinstance(v, Route)})
        return found
