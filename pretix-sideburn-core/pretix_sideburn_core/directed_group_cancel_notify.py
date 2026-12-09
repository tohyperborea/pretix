"""
Notify directed-group leaders when a member ticket is canceled (SID-246).
"""
from __future__ import annotations

from collections import defaultdict

from django.db import transaction
from django.db.models import Q
from django.utils.timezone import now
from django.utils.translation import gettext_noop
from i18nfield.strings import LazyI18nString

from pretix.base.email import get_email_context
from pretix.base.i18n import language
from pretix.base.models import Order, OrderPosition
from pretix.base.services.mail import mail
from pretix.helpers import OF_SELF
from pretix.multidomain.urlreverse import eventreverse_absolute

from .directed_group_services import customer_already_ticketed
from .models import DirectedGroupSlot

LEADER_CANCEL_NOTIFY_ACTION = "pretix_sideburn_core.directed_group.leader.ticket_canceled"

DEFAULT_CANCEL_MAIL_SUBJECT = LazyI18nString.from_gettext(
    gettext_noop("Ticket canceled in your directed group(s) for {event}")
)

DEFAULT_CANCEL_MAIL_TEXT = LazyI18nString.from_gettext(
    gettext_noop(
        """Hello,

{name} ({email}) has canceled their ticket for {product} at {event}.

This affects the following group(s) you lead:

{groups}

The assignee is still listed on your directed groups page so you can clear
the slot and assign it to someone else if you want:

{url}

Best regards,
Your {event} team"""
    )
)


def _position_counts_as_canceled(order: Order, position: OrderPosition) -> bool:
    return order.status == Order.STATUS_CANCELED or position.canceled


def _already_ticketed_siblings(slot: DirectedGroupSlot):
    """Other slots for the same person/product still marked already_ticketed."""
    group = slot.group
    person = Q(email__iexact=slot.email)
    if slot.customer_id:
        person |= Q(customer_id=slot.customer_id)
    qs = (
        DirectedGroupSlot.objects.filter(
            group__event_id=group.event_id,
            group__item_id=group.item_id,
            decision=DirectedGroupSlot.DECISION_ALREADY_TICKETED,
        )
        .exclude(pk=slot.pk)
        .filter(person)
    )
    if group.variation_id:
        qs = qs.filter(group__variation_id=group.variation_id)
    return list(qs.select_related("group", "group__leader", "group__item", "group__event"))


def _set_ticket_canceled(slot: DirectedGroupSlot) -> bool:
    """Set decision to ticket_canceled. Returns True if the row changed."""
    if slot.decision == DirectedGroupSlot.DECISION_TICKET_CANCELED:
        return False
    slot.decision = DirectedGroupSlot.DECISION_TICKET_CANCELED
    slot.decided_at = now()
    slot.save(update_fields=["decision", "decided_at"])
    return True


def _leader_cancel_already_logged(order: Order, leader_id: int, slot_ids: list[int]) -> bool:
    notified = set()
    for entry in order.all_logentries().filter(action_type=LEADER_CANCEL_NOTIFY_ACTION):
        data = entry.parsed_data or {}
        if data.get("leader") == leader_id:
            notified.update(data.get("slots") or [])
    return set(slot_ids).issubset(notified)


def _send_leader_cancel_email(leader, slots: list[DirectedGroupSlot], *, member_slot: DirectedGroupSlot) -> None:
    email = (leader.email or "").strip()
    if not email:
        return
    event = member_slot.group.event
    group_names = sorted({s.group.name for s in slots})
    locale = leader.locale or event.settings.locale
    leader_url = eventreverse_absolute(
        event, "plugins:pretix_sideburn_core:directed_groups.leader"
    )
    with language(locale, event.settings.region):
        mail(
            email,
            DEFAULT_CANCEL_MAIL_SUBJECT,
            DEFAULT_CANCEL_MAIL_TEXT,
            get_email_context(
                event=event,
                name=member_slot.name,
                email=member_slot.email,
                product=str(member_slot.group.item.name),
                groups=", ".join(group_names),
                leader_url=leader_url,
            ),
            event,
            locale,
            customer=leader,
        )


def notify_leaders_of_canceled_directed_tickets(order: Order) -> None:
    """
    Set affected directed-group slots to ticket_canceled and email each leader once.

    Covers full order cancel and individual position cancels. Idempotent via order
    log entries. Does not auto-clear slots.
    """
    order = Order.objects.select_related("event").get(pk=order.pk)
    positions = list(
        OrderPosition.all.filter(order=order, voucher__isnull=False).select_related("voucher")
    )
    canceled = [p for p in positions if _position_counts_as_canceled(order, p)]
    if not canceled:
        return

    voucher_ids = {p.voucher_id for p in canceled if p.voucher_id}
    voucher_slots = list(
        DirectedGroupSlot.objects.filter(voucher_id__in=voucher_ids)
        .select_related(
            "group",
            "group__leader",
            "group__item",
            "group__event",
            "customer",
        )
    )
    if not voucher_slots:
        return

    # person+product -> slots to set (voucher slot + already_ticketed siblings)
    to_set: dict[tuple, list[DirectedGroupSlot]] = {}
    member_slot_by_key: dict[tuple, DirectedGroupSlot] = {}

    for slot in voucher_slots:
        if customer_already_ticketed(
            slot.group, slot.customer, slot.email, exclude_slot=slot
        ):
            continue
        key = (
            slot.customer_id or slot.email.lower(),
            slot.group.item_id,
            slot.group.variation_id,
        )
        siblings = _already_ticketed_siblings(slot)
        existing = to_set.setdefault(key, [])
        seen = {s.pk for s in existing}
        for s in [slot] + siblings:
            if s.pk not in seen:
                existing.append(s)
                seen.add(s.pk)
        member_slot_by_key.setdefault(key, slot)

    if not to_set:
        return

    slots_by_leader: dict[int, list[DirectedGroupSlot]] = defaultdict(list)
    member_for_leader: dict[int, DirectedGroupSlot] = {}

    with transaction.atomic():
        for key, slots in to_set.items():
            member_slot = member_slot_by_key[key]
            for slot in slots:
                locked = (
                    DirectedGroupSlot.objects.select_for_update(of=OF_SELF)
                    .select_related(
                        "group", "group__leader", "group__item", "group__event"
                    )
                    .get(pk=slot.pk)
                )
                _set_ticket_canceled(locked)
                leader = locked.group.leader
                if leader is None or not (leader.email or "").strip():
                    continue
                slots_by_leader[leader.pk].append(locked)
                member_for_leader.setdefault(leader.pk, member_slot)

    for leader_id, slots in slots_by_leader.items():
        slot_ids = [s.pk for s in slots]
        if _leader_cancel_already_logged(order, leader_id, slot_ids):
            continue
        member_slot = member_for_leader[leader_id]
        leader = slots[0].group.leader
        _send_leader_cancel_email(leader, slots, member_slot=member_slot)
        order.log_action(
            LEADER_CANCEL_NOTIFY_ACTION,
            data={
                "leader": leader_id,
                "slots": slot_ids,
                "groups": [s.group_id for s in slots],
                "member_email": member_slot.email,
                "member_name": member_slot.name,
            },
        )
