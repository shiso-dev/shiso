from typing import Any

from django import template

from base.accounts import trusted_browsers

register = template.Library()


@register.simple_tag(takes_context=True)
def trusted_browser_rows(context: Any) -> list[dict[str, Any]]:
    """The signed-in person's trusted browsers, for the Two-step sign-in page."""
    request = context["request"]
    return trusted_browsers.listing(request, request.user)


@register.simple_tag
def trusted_browser_days() -> int:
    return trusted_browsers.lifetime_days()
