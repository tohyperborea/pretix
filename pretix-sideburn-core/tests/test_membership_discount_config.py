from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Event, LogEntry, Organizer, Team, User


@pytest.fixture
def config_event(db, client):
    def setup(permission="event.items:write"):
        return create_config_event(client, permission)

    return setup


def create_config_event(client, permission):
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
    return event


def rule_url(event, action="", **kwargs):
    return reverse(
        f"plugins:pretix_sideburn_core:membership_discounts{action}",
        kwargs={"organizer": event.organizer.slug, "event": event.slug, **kwargs},
    )


@pytest.mark.parametrize(
    ("permission", "status"),
    [("event.items:write", 200), ("event.orders:read", 403)],
)
def test_membership_discount_config_access(client, config_event, permission, status):
    event = config_event(permission)
    organizer = event.organizer
    event_kwargs = {"organizer": organizer.slug, "event": event.slug}
    url = rule_url(event)
    assert client.get(url).status_code == status
    assert client.get(rule_url(event, ".add")).status_code == status
    if status == 200:
        products = client.get(reverse("control:event.items", kwargs=event_kwargs))
        assert products.status_code == 200
        assert f'href="{url}"' in products.content.decode()
        assert "Equity Discounts" in products.content.decode()


def test_equity_group_management_from_discounts(client, config_event):
    event = config_event()
    organizer_kwargs = {"organizer": event.organizer.slug}
    list_url = reverse("control:organizer.membershiptypes", kwargs=organizer_kwargs)
    add_url = reverse("control:organizer.membershiptype.add", kwargs=organizer_kwargs)
    form_url = rule_url(event, ".add")
    assert b"Manage equity groups" not in client.get(rule_url(event)).content
    assert b"Create an equity group" not in client.get(form_url).content

    with scopes_disabled():
        Team.objects.filter(organizer=event.organizer).update(all_organizer_permissions=True)

    assert f'href="{list_url}"'.encode() in client.get(rule_url(event)).content
    assert f'href="{add_url}"'.encode() in client.get(form_url).content
    assert client.post(add_url, {"name_0": "Community group"}).url == list_url
    assert b"Community group" in client.get(list_url).content
    assert b"Community group" in client.get(form_url).content

    with scopes_disabled():
        membership_type = event.organizer.membership_types.get()
        rule = event.membership_discount_rules.create(
            membership_type=membership_type, label="Community discount", discount_percent=25,
        )
    delete_url = reverse(
        "control:organizer.membershiptype.delete",
        kwargs={**organizer_kwargs, "type": membership_type.pk},
    )
    assert client.post(delete_url).url == list_url
    with scopes_disabled():
        assert event.organizer.membership_types.filter(pk=membership_type.pk).exists()
        rule.delete()
    assert client.post(delete_url).url == list_url
    with scopes_disabled():
        assert not event.organizer.membership_types.exists()


def test_membership_discount_crud(client, config_event):
    event = config_event()
    with scopes_disabled():
        membership_type = event.organizer.membership_types.create(name="Member")
        ticket = event.items.create(name="Regular ticket", default_price=20)
        other_ticket = event.items.create(name="Other ticket", default_price=20)

    list_url = rule_url(event)
    add_url = rule_url(event, ".add")
    assert b"created any equity discounts" in client.get(list_url).content
    data = {
        "label": "Member ticket discount",
        "membership_type": membership_type.pk,
        "discount_percent": "25.00",
        "products": [ticket.pk],
    }
    assert client.post(add_url, data).url == list_url
    with scopes_disabled():
        rule = event.membership_discount_rules.get()
        assert rule.discount_percent == Decimal("25.00")
        assert list(rule.products.all()) == [ticket]

    edit_url = rule_url(event, ".edit", pk=rule.pk)
    delete_url = rule_url(event, ".delete", pk=rule.pk)
    body = client.get(list_url).content.decode()
    for expected in (data["label"], "Member", "25.00%", "Regular ticket", edit_url, delete_url):
        assert expected in body
    assert client.get(edit_url).context["form"].initial["label"] == data["label"]
    assert client.post(edit_url, {**data, "products": [other_ticket.pk]}).url == list_url
    assert data["label"].encode() in client.get(delete_url).content
    with scopes_disabled():
        assert list(rule.products.all()) == [other_ticket]
    assert client.post(delete_url).url == list_url
    with scopes_disabled():
        assert not event.membership_discount_rules.exists()
        entries = LogEntry.objects.filter(
            event=event, action_type__startswith="pretix_sideburn_core.membership_discount."
        )
        assert set(entries.values_list("action_type", flat=True)) == {
            f"pretix_sideburn_core.membership_discount.{action}"
            for action in ("added", "changed", "deleted")
        }


def test_membership_discount_rejects_invalid_fields_and_other_event_rules(client, config_event):
    event = config_event()
    with scopes_disabled():
        membership_type = event.organizer.membership_types.create(name="Member")
        ticket = event.items.create(name="Regular ticket", default_price=20)
        other_organizer = Organizer.objects.create(name="Other", slug="other")
        foreign_type = other_organizer.membership_types.create(name="Other member")
        other_event = Event.objects.create(
            organizer=event.organizer, name="Other event", slug="other", date_from=now()
        )
        foreign_ticket = other_event.items.create(name="Other ticket", default_price=20)
        foreign_rule = other_event.membership_discount_rules.create(
            membership_type=membership_type, label="Other rule", discount_percent=20
        )

    add_url = rule_url(event, ".add")
    data = {
        "label": "Member discount",
        "membership_type": membership_type.pk,
        "discount_percent": "25.00",
        "products": [ticket.pk],
    }
    for field, value in (
        ("discount_percent", "100.01"),
        ("membership_type", foreign_type.pk),
        ("products", [foreign_ticket.pk]),
        ("products", []),
    ):
        response = client.post(add_url, {**data, field: value})
        assert field in response.context["form"].errors

    for action in (".edit", ".delete"):
        assert client.post(rule_url(event, action, pk=foreign_rule.pk), data).status_code == 404
    with scopes_disabled():
        assert not event.membership_discount_rules.exists()
        assert other_event.membership_discount_rules.filter(pk=foreign_rule.pk).exists()
