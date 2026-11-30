import pytest
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Event, Organizer, Team, User


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("permission", "status"),
    [("event.items:write", 200), ("event.orders:read", 403)],
)
def test_membership_discount_config_access(client, permission, status):
    with scopes_disabled():
        organizer = Organizer.objects.create(name="Sideburn", slug="sideburn")
        event = Event.objects.create(
            organizer=organizer,
            name="Sideburn Test",
            slug="test",
            date_from=now(),
            plugins="pretix_sideburn_core",
        )
        user = User.objects.create_user("staff@example.org", "password")
        team = Team.objects.create(
            organizer=organizer,
            limit_event_permissions={permission: True},
        )
        team.members.add(user)
        team.limit_events.add(event)

    client.force_login(user)
    event_kwargs = {"organizer": organizer.slug, "event": event.slug}
    url = reverse("plugins:pretix_sideburn_core:membership_discounts", kwargs=event_kwargs)
    assert client.get(url).status_code == status
    if status == 200:
        products = client.get(reverse("control:event.items", kwargs=event_kwargs))
        assert products.status_code == 200
        assert f'href="{url}"' in products.content.decode()
        assert "Discount Memberships" in products.content.decode()
