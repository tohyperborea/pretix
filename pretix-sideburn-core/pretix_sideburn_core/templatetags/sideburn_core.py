from django import template
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext as _

register = template.Library()


def _has_any(orgapermset, *perms):
    return any(p in orgapermset for p in perms)


@register.inclusion_tag(
    "pretix_sideburn_core/fragment/access_list_tabs.html",
    takes_context=True,
)
def access_list_tabs(context, active_tab):
    """
    In-page Allowlist / Denylist tabs, filtered by permission.

    Allowlist requires customers permission and that the allowlist URL is
    registered (SID-223). Denylist requires denylist permission.
    """
    request = context["request"]
    organizer = request.organizer
    orgapermset = request.orgapermset
    kwargs = {"organizer": organizer.slug}
    tabs = []

    if _has_any(orgapermset, "organizer.customers:read", "organizer.customers:write"):
        try:
            tabs.append({
                "id": "allowlist",
                "label": _("Allowlist"),
                "url": reverse("plugins:pretix_sideburn_core:allowlist", kwargs=kwargs),
            })
        except NoReverseMatch:
            pass

    if _has_any(
        orgapermset,
        "organizer.sideburn_denylist:read",
        "organizer.sideburn_denylist:write",
    ):
        tabs.append({
            "id": "denylist",
            "label": _("Denylist"),
            "url": reverse("plugins:pretix_sideburn_core:denylist", kwargs=kwargs),
        })

    return {
        "active_tab": active_tab,
        "tabs": tabs,
        # Avoid a lone tab that duplicates the page heading
        "show_tabs": len(tabs) > 1,
    }
