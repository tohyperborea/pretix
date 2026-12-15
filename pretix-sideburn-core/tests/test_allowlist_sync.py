"""
Allowlist sync plumbing (#226): paid admission tickets on ended events.

Run from the monorepo:
    cd src && pytest ../pretix-sideburn-core/tests/test_allowlist_sync.py -v
"""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.utils.timezone import now
from django_scopes import scopes_disabled

from django.core.cache import cache

from pretix.base.models import Event, Item, Order, OrderPosition, Organizer
from pretix_sideburn_core.allowlist_sync import sync_event_allowlist
from pretix_sideburn_core.models import CustomerAllowlistEntry
from pretix_sideburn_core.signals import sync_allowlists_quarterly


@pytest.fixture
@scopes_disabled()
def env():
    organizer = Organizer.objects.create(name="Dummy", slug="dummy")
    organizer.settings.customer_accounts = True
    past = now() - timedelta(days=7)
    event = Event.objects.create(
        organizer=organizer,
        name="Past Event",
        slug="past",
        date_from=past - timedelta(days=3),
        date_to=past,
        live=True,
        plugins="pretix_sideburn_core",
    )
    admission = Item.objects.create(
        event=event, name="Admission", default_price=100, admission=True, active=True
    )
    merch = Item.objects.create(
        event=event, name="Merch", default_price=20, admission=False, active=True
    )
    customer = organizer.customers.create(
        email="john@example.org", is_verified=True, is_active=True
    )
    other = organizer.customers.create(
        email="jane@example.org", is_verified=True, is_active=True
    )
    channel = organizer.sales_channels.get(identifier="web")
    return {
        "organizer": organizer,
        "event": event,
        "admission": admission,
        "merch": merch,
        "customer": customer,
        "other": other,
        "channel": channel,
    }


def _paid_order(env, customer, item):
    order = Order.objects.create(
        event=item.event,
        customer=customer,
        email=customer.email,
        status=Order.STATUS_PAID,
        total=item.default_price,
        datetime=now(),
        expires=now() + timedelta(days=10),
        sales_channel=env["channel"],
    )
    OrderPosition.objects.create(order=order, item=item, price=item.default_price)
    return order


@pytest.fixture
@scopes_disabled()
def multi_event_attendance(env):
    """Two ended plugin events, each with one paid admission customer."""
    past = now() - timedelta(days=14)
    event2 = Event.objects.create(
        organizer=env["organizer"],
        name="Older Event",
        slug="older",
        date_from=past - timedelta(days=3),
        date_to=past,
        live=True,
        plugins="pretix_sideburn_core",
    )
    admission2 = Item.objects.create(
        event=event2, name="Admission", default_price=100, admission=True, active=True
    )
    customer2 = env["organizer"].customers.create(
        email="alice@example.org", is_verified=True, is_active=True
    )
    _paid_order(env, env["customer"], env["admission"])
    _paid_order(env, customer2, admission2)
    return {
        **env,
        "event2": event2,
        "admission2": admission2,
        "customer2": customer2,
    }


@pytest.mark.django_db
@scopes_disabled()
def test_sync_only_after_event_end(env):
    _paid_order(env, env["customer"], env["admission"])

    env["event"].date_from = now() + timedelta(days=1)
    env["event"].date_to = now() + timedelta(days=3)
    env["event"].save()

    assert sync_event_allowlist(env["event"]) == 0
    assert not CustomerAllowlistEntry.objects.filter(customer=env["customer"]).exists()


@pytest.mark.django_db
@scopes_disabled()
def test_sync_only_admission_items(env):
    _paid_order(env, env["customer"], env["merch"])

    assert sync_event_allowlist(env["event"]) == 0
    assert not CustomerAllowlistEntry.objects.filter(customer=env["customer"]).exists()


@pytest.mark.django_db
@scopes_disabled()
def test_sync_only_paid_with_customer(env):
    pending = Order.objects.create(
        event=env["event"],
        customer=env["customer"],
        email=env["customer"].email,
        status=Order.STATUS_PENDING,
        total=Decimal("100.00"),
        datetime=now(),
        expires=now() + timedelta(days=10),
        sales_channel=env["channel"],
    )
    OrderPosition.objects.create(
        order=pending, item=env["admission"], price=Decimal("100.00")
    )

    no_customer = Order.objects.create(
        event=env["event"],
        customer=None,
        email="anon@example.org",
        status=Order.STATUS_PAID,
        total=Decimal("100.00"),
        datetime=now(),
        expires=now() + timedelta(days=10),
        sales_channel=env["channel"],
    )
    OrderPosition.objects.create(
        order=no_customer, item=env["admission"], price=Decimal("100.00")
    )

    assert sync_event_allowlist(env["event"]) == 0
    assert CustomerAllowlistEntry.objects.count() == 0


@pytest.mark.django_db
@scopes_disabled()
def test_sync_creates_idempotent_and_keeps_existing(env):
    _paid_order(env, env["customer"], env["admission"])
    _paid_order(env, env["other"], env["admission"])

    existing = CustomerAllowlistEntry.objects.create(
        organizer=env["organizer"], customer=env["customer"]
    )

    assert sync_event_allowlist(env["event"]) == 1
    assert CustomerAllowlistEntry.objects.filter(customer=env["other"]).count() == 1
    assert CustomerAllowlistEntry.objects.get(pk=existing.pk).pk == existing.pk

    assert sync_event_allowlist(env["event"]) == 0
    assert CustomerAllowlistEntry.objects.count() == 2


@pytest.mark.django_db
@scopes_disabled()
def test_sync_skips_canceled_positions(env):
    order = Order.objects.create(
        event=env["event"],
        customer=env["customer"],
        email=env["customer"].email,
        status=Order.STATUS_PAID,
        total=Decimal("100.00"),
        datetime=now(),
        expires=now() + timedelta(days=10),
        sales_channel=env["channel"],
    )
    pos = OrderPosition.objects.create(
        order=order, item=env["admission"], price=Decimal("100.00")
    )
    pos.canceled = True
    pos.save()

    assert sync_event_allowlist(env["event"]) == 0


@pytest.mark.django_db
@scopes_disabled()
def test_backfill_command_specific_event(multi_event_attendance):
    assert CustomerAllowlistEntry.objects.count() == 0
    call_command(
        "sync_sideburn_allowlist",
        "--organizer",
        "dummy",
        "--event",
        "past",
    )
    assert CustomerAllowlistEntry.objects.count() == 1
    assert CustomerAllowlistEntry.objects.filter(
        customer=multi_event_attendance["customer"]
    ).exists()
    assert not CustomerAllowlistEntry.objects.filter(
        customer=multi_event_attendance["customer2"]
    ).exists()


@pytest.mark.django_db
@scopes_disabled()
def test_backfill_command_finds_plugin_events(multi_event_attendance):
    assert CustomerAllowlistEntry.objects.count() == 0
    call_command("sync_sideburn_allowlist")
    assert CustomerAllowlistEntry.objects.count() == 2
    assert CustomerAllowlistEntry.objects.filter(
        customer=multi_event_attendance["customer"]
    ).exists()
    assert CustomerAllowlistEntry.objects.filter(
        customer=multi_event_attendance["customer2"]
    ).exists()


@pytest.mark.django_db
@scopes_disabled()
def test_backfill_command_dry_run(multi_event_attendance):
    assert CustomerAllowlistEntry.objects.count() == 0
    call_command("sync_sideburn_allowlist", "--dry-run")
    assert CustomerAllowlistEntry.objects.count() == 0

    assert sync_event_allowlist(multi_event_attendance["event"], dry_run=True) == 1
    assert CustomerAllowlistEntry.objects.count() == 0


@pytest.mark.django_db
@scopes_disabled()
def test_quarterly_periodic_sync(multi_event_attendance):
    cache.clear()
    assert CustomerAllowlistEntry.objects.count() == 0
    sync_allowlists_quarterly(None)
    assert CustomerAllowlistEntry.objects.count() == 2
