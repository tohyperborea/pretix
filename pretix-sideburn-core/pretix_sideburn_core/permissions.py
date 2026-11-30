"""
Sideburn Core organizer permissions.

Registered via ``register_organizer_permission_groups``.
"""
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _

from pretix.base.permissions import OPTS_READ_WRITE, PermissionGroup
from pretix.base.signals import register_organizer_permission_groups


@receiver(
    register_organizer_permission_groups,
    dispatch_uid="sideburn_core_organizer_permissions",
)
def register_sideburn_organizer_permissions(sender, **kwargs):
    return [
        PermissionGroup(
            name="organizer.sideburn_denylist",
            label=_("Denylist"),
            actions=["read", "write"],
            options=OPTS_READ_WRITE,
            help_text=_(
                "View and manage the customer denylist. Also requires Customers read access."
            ),
        ),
    ]
