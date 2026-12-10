"""
Directed Group Management assignment services (SID-231, SID-234).

Admin/leader/assignee views call these. Familiarity is always via
``get_customer_familiarity_status`` (mock in unit tests).
"""
from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _

from pretix.base.models import Order, OrderPosition, Voucher, WaitingListEntry
from pretix.helpers import OF_SELF

from .customer_familiarity_status import get_customer_familiarity_status
from .dgm import dgm_enabled, dgm_leader_editing_closed
from .directed_group_status import get_slot_display_status
from .models import CustomerAllowlistEntry, DirectedGroup, DirectedGroupSlot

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


def _voucher_tag(group: DirectedGroup) -> str:
    """Single pretix voucher tag: ``Category | Group`` or just the group name."""
    if group.category_id:
        return f"{group.category.name} | {group.name}"[:255]
    return group.name[:255]


def _voucher_comment(slot: DirectedGroupSlot) -> str:
    return _("Directed group {group} for {email} / {name}").format(
        group=slot.group.name,
        email=slot.email,
        name=slot.name,
    )


@transaction.atomic
def _create_and_attach_voucher(slot: DirectedGroupSlot, user=None) -> Voucher:
    group = slot.group
    event = group.event
    tag = _voucher_tag(group)
    comment = _voucher_comment(slot)
    voucher = Voucher.objects.create(
        event=event,
        max_usages=1,
        valid_until=now() + timedelta(hours=event.settings.waiting_list_hours),
        item=group.item,
        variation=group.variation,
        tag=tag,
        comment=comment,
        block_quota=True,
        allow_ignore_quota=False,
    )
    voucher.log_action(
        "pretix.voucher.added",
        {
            "item": group.item_id,
            "variation": group.variation_id,
            "tag": tag,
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


def _slot_owned_by_customer(slot: DirectedGroupSlot, customer) -> bool:
    if slot.customer_id and slot.customer_id == customer.pk:
        return True
    return bool(customer.email) and slot.email.lower() == customer.email.lower()


def assignee_slots_for_event(event, customer):
    """Directed-group slots on ``event`` belonging to ``customer`` (by FK or email)."""
    person = Q(email__iexact=customer.email)
    if customer.pk:
        person |= Q(customer_id=customer.pk)
    return (
        DirectedGroupSlot.objects.filter(group__event=event)
        .filter(person)
        .select_related(
            "group",
            "group__item",
            "group__variation",
            "group__category",
            "voucher",
            "customer",
        )
        .order_by("group__item_id", "group__variation_id", "group__name", "pk")
    )


def _product_key(slot: DirectedGroupSlot):
    return (slot.group.item_id, slot.group.variation_id)


def swap_eligible_pairs_for_event(event, customer) -> list[dict]:
    """
    Swap-eligible groups for ``customer`` on ``event``.

    Each dict has ``ticketed`` (one ``ticket_purchased`` slot) and ``already``
    (list of ``already_ticketed`` siblings for the same product key).
    """
    by_product: dict[tuple, dict] = {}
    for slot in assignee_slots_for_event(event, customer):
        status = get_slot_display_status(slot)
        key = _product_key(slot)
        bucket = by_product.setdefault(key, {"ticketed": [], "already": []})
        if status == "ticket_purchased" and slot.voucher_id:
            bucket["ticketed"].append(slot)
        elif status == "already_ticketed":
            bucket["already"].append(slot)

    pairs = []
    for bucket in by_product.values():
        if len(bucket["ticketed"]) == 1 and bucket["already"]:
            pairs.append({"ticketed": bucket["ticketed"][0], "already": bucket["already"]})
    return pairs


def customer_has_swap_eligible_pair(event, customer) -> bool:
    return bool(swap_eligible_pairs_for_event(event, customer))


@transaction.atomic
def swap_slot_provenance(
    ticketed_slot: DirectedGroupSlot,
    already_slot: DirectedGroupSlot,
    *,
    customer,
) -> tuple[DirectedGroupSlot, DirectedGroupSlot]:
    """
    Move voucher ownership from a ``ticket_purchased`` slot to an
    ``already_ticketed`` sibling for the same product (assignee-driven).
    """
    ids = sorted([ticketed_slot.pk, already_slot.pk])
    locked = {
        s.pk: s
        for s in DirectedGroupSlot.objects.select_for_update(of=OF_SELF)
        .select_related(
            "group",
            "group__event",
            "group__category",
            "voucher",
            "customer",
        )
        .filter(pk__in=ids)
    }
    if ticketed_slot.pk not in locked or already_slot.pk not in locked:
        raise DirectedGroupServiceError("invalid_state", _("One of the slots no longer exists."))
    ticketed_slot = locked[ticketed_slot.pk]
    already_slot = locked[already_slot.pk]

    if not _slot_owned_by_customer(ticketed_slot, customer) or not _slot_owned_by_customer(
        already_slot, customer
    ):
        raise DirectedGroupServiceError(
            "not_owner",
            _("You can only change ticket provenance for your own assignments."),
        )

    tg, ag = ticketed_slot.group, already_slot.group
    if (
        tg.event_id != ag.event_id
        or tg.item_id != ag.item_id
        or tg.variation_id != ag.variation_id
    ):
        raise DirectedGroupServiceError(
            "product_mismatch",
            _("Both assignments must be for the same product."),
        )

    if get_slot_display_status(ticketed_slot) != "ticket_purchased" or not ticketed_slot.voucher_id:
        raise DirectedGroupServiceError(
            "invalid_state",
            _("The current ticket source must be a purchased directed-group ticket."),
        )
    if get_slot_display_status(already_slot) != "already_ticketed":
        raise DirectedGroupServiceError(
            "invalid_state",
            _("The target assignment must be marked already ticketed."),
        )

    voucher = ticketed_slot.voucher
    when = now()
    new_tag = _voucher_tag(already_slot.group)
    new_comment = _voucher_comment(already_slot)

    ticketed_slot.voucher = None
    ticketed_slot.decision = DirectedGroupSlot.DECISION_ALREADY_TICKETED
    ticketed_slot.decided_at = when
    ticketed_slot.decided_by = None
    ticketed_slot.save(
        update_fields=["voucher", "decision", "decided_at", "decided_by"]
    )

    already_slot.voucher = voucher
    already_slot.decision = ""
    already_slot.decided_at = when
    already_slot.decided_by = None
    already_slot.save(
        update_fields=["voucher", "decision", "decided_at", "decided_by"]
    )

    if voucher.tag != new_tag or voucher.comment != new_comment:
        voucher.tag = new_tag
        voucher.comment = new_comment
        voucher.save(update_fields=["tag", "comment"])
        voucher.log_action(
            "pretix.voucher.changed",
            {
                "tag": new_tag,
                "comment": new_comment,
                "source": "directed-group-provenance-swap",
                "directed_group_slot": already_slot.pk,
            },
        )

    return ticketed_slot, already_slot


def find_ticketed_sibling_for_claim(already_slot: DirectedGroupSlot, customer):
    """
    Resolve the unique ``ticket_purchased`` sibling for an ``already_ticketed``
    claim, or raise ``DirectedGroupServiceError``.
    """
    if not _slot_owned_by_customer(already_slot, customer):
        raise DirectedGroupServiceError(
            "not_owner",
            _("You can only change ticket provenance for your own assignments."),
        )
    if get_slot_display_status(already_slot) != "already_ticketed":
        raise DirectedGroupServiceError(
            "invalid_state",
            _("The target assignment must be marked already ticketed."),
        )

    candidates = []
    for slot in assignee_slots_for_event(already_slot.group.event, customer):
        if slot.pk == already_slot.pk:
            continue
        if _product_key(slot) != _product_key(already_slot):
            continue
        if get_slot_display_status(slot) == "ticket_purchased" and slot.voucher_id:
            candidates.append(slot)

    if len(candidates) == 0:
        raise DirectedGroupServiceError(
            "invalid_state",
            _("There is no purchased directed-group ticket to move to this group."),
        )
    if len(candidates) > 1:
        raise DirectedGroupServiceError(
            "invalid_state",
            _("Multiple purchased tickets found; contact Sideburn admin for help."),
        )
    return candidates[0]
