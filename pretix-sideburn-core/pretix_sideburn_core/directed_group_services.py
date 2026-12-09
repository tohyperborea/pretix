"""
Directed Group Management assignment services (SID-231).

No UI — admin/leader views call these. Familiarity is always via
``get_customer_familiarity_status`` (mock in unit tests).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _

from pretix.base.email import get_email_context
from pretix.base.i18n import language
from pretix.base.models import Order, OrderPosition, Voucher, WaitingListEntry
from pretix.base.services.mail import mail
from pretix.helpers import OF_SELF
from pretix.multidomain.urlreverse import eventreverse_absolute

from .customer_familiarity_status import get_customer_familiarity_status
from .dgm import (
    DEFAULT_CANCEL_MAIL_SUBJECT, DEFAULT_CANCEL_MAIL_TEXT, dgm_enabled,
    dgm_leader_editing_closed,
)
from .directed_group_status import get_slot_display_status
from .models import CustomerAllowlistEntry, DirectedGroup, DirectedGroupSlot

LEADER_CANCEL_NOTIFY_ACTION = "pretix_sideburn_core.directed_group.leader.ticket_canceled"

CLEARABLE_STATUSES = frozenset({
    "denied",
    "no_account",
    "already_ticketed",
    "voucher_expired",
    "ticket_canceled",
    "approval_pending",
})


class DirectedGroupServiceError(Exception):
    """Raised when a DGM mutation cannot proceed. ``code`` is a stable string."""

    def __init__(self, code: str, message: str | None = None):
        self.code = code
        super().__init__(message or code)


def _require_leader_mutable(group: DirectedGroup) -> None:
    event = group.event
    if not dgm_enabled(event, group.item_id):
        raise DirectedGroupServiceError("dgm_disabled", _("Directed groups are disabled for this product."))
    if dgm_leader_editing_closed(event, group.item_id):
        raise DirectedGroupServiceError(
            "leader_deadline",
            _("The leader deadline for this product has passed."),
        )


def _lookup_customer(group: DirectedGroup, email: str):
    return group.event.organizer.customers.filter(email__iexact=email).first()


def _lock_slot(slot: DirectedGroupSlot) -> DirectedGroupSlot:
    """Reload ``slot`` with a row lock. Caller must be inside ``transaction.atomic``."""
    return (
        DirectedGroupSlot.objects.select_for_update(of=OF_SELF)
        .select_related("group", "group__event", "customer", "voucher")
        .get(pk=slot.pk)
    )


def customer_already_ticketed(
    group: DirectedGroup, customer, email: str, *, exclude_slot: DirectedGroupSlot | None = None
) -> bool:
    """
    True when this person already has a seat for the group's event+item
    (and variation when the group has one): paid/pending position, another
    directed-group slot with a live voucher / purchased ticket, or an active
    waiting-list (or other linked) voucher for the same product.
    """
    event = group.event
    item_id = group.item_id
    variation_id = group.variation_id

    pos_qs = OrderPosition.objects.filter(
        order__event=event,
        item_id=item_id,
        canceled=False,
        order__status__in=(Order.STATUS_PAID, Order.STATUS_PENDING),
    ).filter(
        Q(order__customer=customer)
        | Q(attendee_email__iexact=email)
        | Q(order__email__iexact=email)
    )
    if variation_id:
        pos_qs = pos_qs.filter(variation_id=variation_id)
    if pos_qs.exists():
        return True

    slot_qs = DirectedGroupSlot.objects.filter(
        group__event=event,
        group__item_id=item_id,
    ).filter(Q(customer=customer) | Q(email__iexact=email))
    if variation_id:
        slot_qs = slot_qs.filter(group__variation_id=variation_id)
    if exclude_slot is not None and exclude_slot.pk:
        slot_qs = slot_qs.exclude(pk=exclude_slot.pk)

    for other in slot_qs.select_related("voucher", "group"):
        status = get_slot_display_status(other)
        if status in ("voucher_sent", "ticket_purchased"):
            return True

    wle_qs = WaitingListEntry.objects.filter(
        event=event,
        email__iexact=email,
        item_id=item_id,
        voucher__isnull=False,
    ).select_related("voucher")
    if variation_id:
        wle_qs = wle_qs.filter(variation_id=variation_id)
    for wle in wle_qs:
        if wle.voucher.is_active():
            return True

    return False


def _send_voucher_email(slot: DirectedGroupSlot, voucher: Voucher, user=None) -> None:
    # TODO: SID-243
    pass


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


def _stamp_ticket_canceled(slot: DirectedGroupSlot) -> bool:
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
    Stamp affected directed-group slots as ticket_canceled and email each leader once.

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

    # person+product -> slots to stamp (voucher slot + already_ticketed siblings)
    to_stamp: dict[tuple, list[DirectedGroupSlot]] = {}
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
        existing = to_stamp.setdefault(key, [])
        seen = {s.pk for s in existing}
        for s in [slot] + siblings:
            if s.pk not in seen:
                existing.append(s)
                seen.add(s.pk)
        member_slot_by_key.setdefault(key, slot)

    if not to_stamp:
        return

    stamped_by_leader: dict[int, list[DirectedGroupSlot]] = defaultdict(list)
    member_for_leader: dict[int, DirectedGroupSlot] = {}

    with transaction.atomic():
        for key, slots in to_stamp.items():
            member_slot = member_slot_by_key[key]
            for slot in slots:
                locked = (
                    DirectedGroupSlot.objects.select_for_update(of=OF_SELF)
                    .select_related(
                        "group", "group__leader", "group__item", "group__event"
                    )
                    .get(pk=slot.pk)
                )
                _stamp_ticket_canceled(locked)
                leader = locked.group.leader
                if leader is None or not (leader.email or "").strip():
                    continue
                stamped_by_leader[leader.pk].append(locked)
                member_for_leader.setdefault(leader.pk, member_slot)

    for leader_id, slots in stamped_by_leader.items():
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


@transaction.atomic
def _create_and_attach_voucher(slot: DirectedGroupSlot, user=None) -> Voucher:
    group = slot.group
    event = group.event
    comment = _("Directed group {group} for {email} / {name}").format(
        group=group.name,
        email=slot.email,
        name=slot.name,
    )
    voucher = Voucher.objects.create(
        event=event,
        max_usages=1,
        valid_until=now() + timedelta(hours=event.settings.waiting_list_hours),
        item=group.item,
        variation=group.variation,
        tag="directed-group",
        comment=comment,
        block_quota=True,
        allow_ignore_quota=False,
    )
    voucher.log_action(
        "pretix.voucher.added",
        {
            "item": group.item_id,
            "variation": group.variation_id,
            "tag": "directed-group",
            "block_quota": True,
            "valid_until": voucher.valid_until.isoformat() if voucher.valid_until else None,
            "max_usages": 1,
            "source": "directed-group",
            "directed_group_slot": slot.pk,
        },
        user=user,
    )
    slot.voucher = voucher
    slot.decision = ""
    slot.decided_at = now()
    if user is not None:
        slot.decided_by = user
    slot.save(update_fields=["voucher", "decision", "decided_at", "decided_by"])
    _send_voucher_email(slot, voucher, user=user)
    return voucher


def _resolve_slot(slot: DirectedGroupSlot, user=None) -> DirectedGroupSlot:
    """
    Look up the assignee's customer and apply already-ticketed / familiarity / voucher.

    Used by ``submit_slot`` (after create), ``retry_slot``, ``resend_voucher``, and
    ``approve_slot`` (after allowlisting).
    """
    customer = _lookup_customer(slot.group, slot.email)
    if customer is None:
        slot.customer = None
        slot.decision = DirectedGroupSlot.DECISION_NO_ACCOUNT
        slot.save()
        return slot

    slot.customer = customer
    if customer_already_ticketed(slot.group, customer, slot.email, exclude_slot=slot):
        slot.decision = DirectedGroupSlot.DECISION_ALREADY_TICKETED
        slot.decided_at = now()
        slot.save()
        return slot

    status = get_customer_familiarity_status(customer)
    if status == "deny":
        slot.decision = DirectedGroupSlot.DECISION_REJECTED
        slot.decided_at = now()
        slot.save()
        return slot
    if status == "allow":
        # voucher create clears decision; no intermediate empty save
        _create_and_attach_voucher(slot, user=user)
        slot.refresh_from_db()
        return slot
    # unfamiliar (or anything else) → pending approval
    slot.decision = DirectedGroupSlot.DECISION_PENDING
    slot.decided_at = None
    slot.decided_by = None
    slot.save()
    return slot


@transaction.atomic
def submit_slot(
    group: DirectedGroup,
    name: str,
    email: str,
    *,
    as_leader: bool = True,
    user=None,
) -> DirectedGroupSlot:
    """
    Create a slot for ``name``/``email`` and run familiarity / voucher flow.

    Leader calls must pass ``as_leader=True`` (default) so enable/deadline gates apply.
    Locks the group row so concurrent submits cannot exceed ``slot_count``.
    """
    group = DirectedGroup.objects.select_for_update(of=OF_SELF).select_related(
        "event", "item", "variation"
    ).get(pk=group.pk)

    if as_leader:
        _require_leader_mutable(group)

    email = (email or "").lower().strip()
    name = (name or "").strip()
    if not email:
        raise DirectedGroupServiceError("invalid_email", _("Enter an email address."))
    if not name:
        raise DirectedGroupServiceError("invalid_name", _("Enter a name."))
    if group.slots_remaining < 1:
        raise DirectedGroupServiceError("capacity", _("This group has no remaining slots."))
    if group.slots.filter(email__iexact=email).exists():
        raise DirectedGroupServiceError(
            "duplicate_email",
            _("This email is already assigned in this group."),
        )

    slot = DirectedGroupSlot(group=group, name=name, email=email)
    slot.save()
    return _resolve_slot(slot, user=user)


@transaction.atomic
def retry_slot(slot: DirectedGroupSlot, *, as_leader: bool = True, user=None) -> DirectedGroupSlot:
    """Re-search for a customer on a ``no_account`` slot, then same resolve as submit."""
    slot = _lock_slot(slot)
    if as_leader:
        _require_leader_mutable(slot.group)
    if get_slot_display_status(slot) != "no_account":
        raise DirectedGroupServiceError(
            "invalid_state",
            _("Only slots without an account can be retried."),
        )
    return _resolve_slot(slot, user=user)


@transaction.atomic
def approve_slot(slot: DirectedGroupSlot, user=None) -> DirectedGroupSlot:
    """Admin approve: allowlist, then re-resolve (voucher / already_ticketed / deny)."""
    slot = _lock_slot(slot)
    if slot.decision != DirectedGroupSlot.DECISION_PENDING:
        raise DirectedGroupServiceError(
            "invalid_state",
            _("Only pending slots can be approved."),
        )
    if slot.customer_id is None:
        raise DirectedGroupServiceError(
            "no_customer",
            _("This slot has no customer account; the leader must retry after registration."),
        )

    CustomerAllowlistEntry.objects.get_or_create(
        organizer=slot.group.event.organizer,
        customer=slot.customer,
        defaults={"created_by": user},
    )
    return _resolve_slot(slot, user=user)


@transaction.atomic
def reject_slot(slot: DirectedGroupSlot, user=None) -> DirectedGroupSlot:
    """Admin reject a pending slot."""
    slot = _lock_slot(slot)
    if slot.decision != DirectedGroupSlot.DECISION_PENDING:
        raise DirectedGroupServiceError(
            "invalid_state",
            _("Only pending slots can be rejected."),
        )
    slot.decision = DirectedGroupSlot.DECISION_REJECTED
    slot.decided_at = now()
    slot.decided_by = user
    slot.save(update_fields=["decision", "decided_at", "decided_by"])
    return slot


@transaction.atomic
def resend_voucher(slot: DirectedGroupSlot, *, as_leader: bool = True, user=None) -> DirectedGroupSlot:
    """Re-resolve an expired voucher slot (account / already-ticketed / familiarity).

    Allowlisted assignees auto-approve again and get a new voucher; the old
    voucher is left expired. Otherwise the slot may move to no_account,
    already_ticketed, denied, or approval_pending.
    """
    slot = _lock_slot(slot)
    if as_leader:
        _require_leader_mutable(slot.group)
    if get_slot_display_status(slot) != "voucher_expired":
        raise DirectedGroupServiceError(
            "invalid_state",
            _("Only expired vouchers can be re-sent."),
        )
    return _resolve_slot(slot, user=user)


@transaction.atomic
def clear_slot(slot: DirectedGroupSlot, *, as_leader: bool = True) -> None:
    """Delete the slot row when display status allows (frees capacity)."""
    slot = _lock_slot(slot)
    if as_leader:
        _require_leader_mutable(slot.group)
    status = get_slot_display_status(slot)
    if status not in CLEARABLE_STATUSES:
        raise DirectedGroupServiceError(
            "invalid_state",
            _("This slot cannot be cleared in its current state."),
        )
    slot.delete()
