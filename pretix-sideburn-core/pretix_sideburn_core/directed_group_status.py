"""
Derived display status for directed-group slots (admin / leader / assignee UI).
"""
from __future__ import annotations

from typing import Literal

from django.utils.translation import gettext_lazy as _

from pretix.base.models import Order, OrderPosition

from .models import DirectedGroupSlot

SlotDisplayStatus = Literal[
    "empty",
    "no_account",
    "already_ticketed",
    "denied",
    "approval_pending",
    "ticket_purchased",
    "ticket_canceled",
    "voucher_expired",
    "voucher_sent",
]

SLOT_STATUS_LABELS = {
    "empty": _("Empty"),
    "no_account": _("No account"),
    "already_ticketed": _("Already ticketed"),
    "denied": _("Denied"),
    "approval_pending": _("Pending approval"),
    "ticket_purchased": _("Ticket purchased"),
    "ticket_canceled": _("Ticket canceled"),
    "voucher_expired": _("Voucher expired"),
    "voucher_sent": _("Voucher sent"),
}

SLOT_STATUS_HELP = {
    "no_account": _(
        "No Sideburn account exists for this email yet. Ask them to register, then retry."
    ),
    "already_ticketed": _(
        "This person already has a ticket or voucher for this product through another avenue. "
        "Clear the slot to free capacity."
    ),
    "denied": _(
        "This assignment was denied. Contact Sideburn admin if you believe this is a mistake, or clear the slot."
    ),
    "approval_pending": _("Waiting for Sideburn admin approval."),
    "voucher_sent": _("A voucher was emailed. Remind them to complete their purchase."),
    "voucher_expired": _("The voucher expired. Re-send a new voucher or clear the slot."),
    "ticket_canceled": _("The ticket was canceled. Clear the slot to free capacity."),
    "ticket_purchased": _("Ticket purchased."),
}

# Slot status chips: orange = leader must act; yellow = someone else must act
# (admin / assignee); green / blue = settled; red = failed / canceled.
# ``label-dgm-orange`` is defined in static/.../directed_groups_list.css.
SLOT_STATUS_LABEL_CLASS = {
    "empty": "label-default",
    "ticket_purchased": "label-success",
    "already_ticketed": "label-info",
    "approval_pending": "label-warning",  # admin
    "voucher_sent": "label-warning",  # assignee
    "no_account": "label-dgm-orange",  # leader
    "voucher_expired": "label-dgm-orange",  # leader
    "denied": "label-danger",
    "ticket_canceled": "label-danger",
}


def get_slot_display_status(slot: DirectedGroupSlot) -> SlotDisplayStatus:
    """
    Derived display status for a directed-group slot.

    Workflow decisions (no_account / already_ticketed / rejected / pending) win over
    voucher/order state. After a voucher is sent, decision is cleared and status comes
    from the voucher and its order positions.

    ``ticket_purchased`` requires a paid order; unpaid/pending orders stay
    ``voucher_sent``.
    """
    if slot.decision == DirectedGroupSlot.DECISION_NO_ACCOUNT:
        return "no_account"
    if slot.decision == DirectedGroupSlot.DECISION_ALREADY_TICKETED:
        return "already_ticketed"
    if slot.decision == DirectedGroupSlot.DECISION_REJECTED:
        return "denied"
    if slot.decision == DirectedGroupSlot.DECISION_PENDING:
        return "approval_pending"

    voucher = slot.voucher
    if voucher is None:
        return "empty"

    if OrderPosition.objects.filter(
        voucher=voucher, order__status=Order.STATUS_PAID
    ).exists():
        return "ticket_purchased"
    if OrderPosition.all.filter(voucher=voucher, canceled=True).exists():
        return "ticket_canceled"
    if voucher.is_expired() and not voucher.is_fully_redeemed():
        return "voucher_expired"
    return "voucher_sent"
