"""
SID-246: notify group leaders when a directed-group member ticket is canceled.

Run from the monorepo:
    cd src && pytest ../pretix-sideburn-core/tests/test_directed_group_cancel_notify.py -v
"""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core import mail as djmail
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import (
    Event, Item, Order, OrderPosition, Organizer, Quota, Voucher,
)
from pretix.base.services.orders import OrderChangeManager, cancel_order
from pretix_sideburn_core.dgm import set_dgm_enabled
from pretix_sideburn_core.directed_group_services import (
    LEADER_CANCEL_NOTIFY_ACTION, notify_leaders_of_canceled_directed_tickets,
)
from pretix_sideburn_core.directed_group_status import get_slot_display_status
from pretix_sideburn_core.models import DirectedGroup, DirectedGroupSlot


@pytest.fixture
@scopes_disabled()
def env():
    organizer = Organizer.objects.create(name="Dummy", slug="dummy-cancel")
    organizer.settings.customer_accounts = True
    event = Event.objects.create(
        organizer=organizer,
        name="Dummy",
        slug="dummy",
        date_from=now(),
        live=True,
        plugins="pretix_sideburn_core",
    )
    item = Item.objects.create(event=event, name="GA", default_price=100, admission=True)
    quota = Quota.objects.create(event=event, name="Q", size=20)
    quota.items.add(item)
    set_dgm_enabled(event, item.pk, True)

    leader_a = organizer.customers.create(
        email="leader-a@example.org", is_verified=True, is_active=True
    )
    leader_b = organizer.customers.create(
        email="leader-b@example.org", is_verified=True, is_active=True
    )
    assignee = organizer.customers.create(
        email="assignee@example.org", is_verified=True, is_active=True
    )

    group_a = DirectedGroup.objects.create(
        event=event, item=item, leader=leader_a, name="Camp Foo", slot_count=3
    )
    group_b = DirectedGroup.objects.create(
        event=event, item=item, leader=leader_a, name="Camp Bar", slot_count=3
    )
    group_c = DirectedGroup.objects.create(
        event=event, item=item, leader=leader_b, name="Camp Baz", slot_count=3
    )

    return {
        "organizer": organizer,
        "event": event,
        "item": item,
        "leader_a": leader_a,
        "leader_b": leader_b,
        "assignee": assignee,
        "group_a": group_a,
        "group_b": group_b,
        "group_c": group_c,
    }


def _voucher(env, *, redeemed=1):
    return Voucher.objects.create(
        event=env["event"],
        item=env["item"],
        max_usages=1,
        redeemed=redeemed,
        block_quota=True,
        tag="directed-group",
        valid_until=now() + timedelta(hours=72),
    )


def _paid_order_with_voucher(env, voucher, *, price=Decimal("100.00")):
    order = Order.objects.create(
        event=env["event"],
        status=Order.STATUS_PAID,
        expires=now() + timedelta(days=3),
        total=price,
        email=env["assignee"].email,
        sales_channel=env["organizer"].sales_channels.get(identifier="web"),
    )
    pos = OrderPosition.objects.create(
        order=order,
        item=env["item"],
        voucher=voucher,
        price=price,
        attendee_email=env["assignee"].email,
    )
    return order, pos


def _ticket_slot(env, group, voucher):
    return DirectedGroupSlot.objects.create(
        group=group,
        name="Alex",
        email=env["assignee"].email,
        customer=env["assignee"],
        voucher=voucher,
        decision="",
    )


def _already_ticketed_slot(env, group):
    return DirectedGroupSlot.objects.create(
        group=group,
        name="Alex",
        email=env["assignee"].email,
        customer=env["assignee"],
        decision=DirectedGroupSlot.DECISION_ALREADY_TICKETED,
    )


@pytest.mark.django_db
@scopes_disabled()
def test_full_cancel_stamps_slot_and_emails_leader(env):
    voucher = _voucher(env)
    slot = _ticket_slot(env, env["group_a"], voucher)
    order, _pos = _paid_order_with_voucher(env, voucher)

    djmail.outbox = []
    cancel_order(order.pk, send_mail=False)

    slot.refresh_from_db()
    assert slot.decision == DirectedGroupSlot.DECISION_TICKET_CANCELED
    assert get_slot_display_status(slot) == "ticket_canceled"
    assert slot.name == "Alex"
    assert len(djmail.outbox) == 1
    assert djmail.outbox[0].to == ["leader-a@example.org"]
    assert "Alex" in djmail.outbox[0].body
    assert "Camp Foo" in djmail.outbox[0].body
    assert "assignee@example.org" in djmail.outbox[0].body


@pytest.mark.django_db
@scopes_disabled()
def test_already_ticketed_siblings_stamped_and_leaders_batched(env):
    voucher = _voucher(env)
    slot_a = _ticket_slot(env, env["group_a"], voucher)
    slot_b = _already_ticketed_slot(env, env["group_b"])  # same leader
    slot_c = _already_ticketed_slot(env, env["group_c"])  # other leader
    order, _pos = _paid_order_with_voucher(env, voucher)

    djmail.outbox = []
    cancel_order(order.pk, send_mail=False)

    for slot in (slot_a, slot_b, slot_c):
        slot.refresh_from_db()
        assert slot.decision == DirectedGroupSlot.DECISION_TICKET_CANCELED
        assert slot.name == "Alex"

    assert len(djmail.outbox) == 2
    by_to = {m.to[0]: m for m in djmail.outbox}
    assert "leader-a@example.org" in by_to
    assert "leader-b@example.org" in by_to
    assert "Camp Foo" in by_to["leader-a@example.org"].body
    assert "Camp Bar" in by_to["leader-a@example.org"].body
    assert "Camp Baz" in by_to["leader-b@example.org"].body


@pytest.mark.django_db
@scopes_disabled()
def test_position_cancel_via_order_change(env):
    voucher = _voucher(env)
    slot = _ticket_slot(env, env["group_a"], voucher)
    order, pos = _paid_order_with_voucher(env, voucher)
    # Keep another position so cancel does not empty the order. Use a different
    # attendee so the assignee is not still considered ticketed after cancel.
    OrderPosition.objects.create(
        order=order,
        item=env["item"],
        price=Decimal("100.00"),
        attendee_email="other@example.org",
    )
    order.email = "order-owner@example.org"
    order.total = Decimal("200.00")
    order.save(update_fields=["email", "total"])

    djmail.outbox = []
    ocm = OrderChangeManager(order, None)
    ocm.cancel(pos)
    ocm.commit()

    slot.refresh_from_db()
    assert slot.decision == DirectedGroupSlot.DECISION_TICKET_CANCELED
    leader_mails = [m for m in djmail.outbox if m.to == ["leader-a@example.org"]]
    assert len(leader_mails) == 1
    assert "Alex" in leader_mails[0].body


@pytest.mark.django_db
@scopes_disabled()
def test_no_leader_email_skipped(env):
    env["leader_a"].email = ""
    env["leader_a"].save(update_fields=["email"])
    voucher = _voucher(env)
    slot = _ticket_slot(env, env["group_a"], voucher)
    order, _pos = _paid_order_with_voucher(env, voucher)

    djmail.outbox = []
    cancel_order(order.pk, send_mail=False)

    slot.refresh_from_db()
    assert slot.decision == DirectedGroupSlot.DECISION_TICKET_CANCELED
    assert len(djmail.outbox) == 0


@pytest.mark.django_db
@scopes_disabled()
def test_non_dgs_voucher_ignored(env):
    voucher = Voucher.objects.create(
        event=env["event"],
        item=env["item"],
        max_usages=1,
        redeemed=1,
        block_quota=True,
        tag="other",
        valid_until=now() + timedelta(hours=72),
    )
    order, _pos = _paid_order_with_voucher(env, voucher)

    djmail.outbox = []
    cancel_order(order.pk, send_mail=False)
    assert len(djmail.outbox) == 0


@pytest.mark.django_db
@scopes_disabled()
def test_still_live_ticket_skips_stamp_and_notify(env):
    voucher = _voucher(env)
    slot = _ticket_slot(env, env["group_a"], voucher)
    sibling = _already_ticketed_slot(env, env["group_b"])
    order, _pos = _paid_order_with_voucher(env, voucher)

    other_voucher = _voucher(env)
    _paid_order_with_voucher(env, other_voucher)

    # Link a second live seat to the assignee via another DGS voucher slot
    # so customer_already_ticketed stays true after canceling ``order``.
    other_group = DirectedGroup.objects.create(
        event=env["event"],
        item=env["item"],
        leader=env["leader_b"],
        name="Other Camp",
        slot_count=2,
    )
    DirectedGroupSlot.objects.create(
        group=other_group,
        name="Alex",
        email=env["assignee"].email,
        customer=env["assignee"],
        voucher=other_voucher,
        decision="",
    )

    djmail.outbox = []
    cancel_order(order.pk, send_mail=False)

    slot.refresh_from_db()
    sibling.refresh_from_db()
    assert slot.decision == ""
    assert sibling.decision == DirectedGroupSlot.DECISION_ALREADY_TICKETED
    assert len(djmail.outbox) == 0


@pytest.mark.django_db
@scopes_disabled()
def test_idempotent_across_repeated_handler(env):
    voucher = _voucher(env)
    slot = _ticket_slot(env, env["group_a"], voucher)
    order, _pos = _paid_order_with_voucher(env, voucher)

    djmail.outbox = []
    cancel_order(order.pk, send_mail=False)
    assert len(djmail.outbox) == 1

    djmail.outbox = []
    notify_leaders_of_canceled_directed_tickets(order)
    assert len(djmail.outbox) == 0
    assert (
        order.all_logentries()
        .filter(action_type=LEADER_CANCEL_NOTIFY_ACTION)
        .count()
        == 1
    )

    slot.refresh_from_db()
    assert slot.decision == DirectedGroupSlot.DECISION_TICKET_CANCELED
