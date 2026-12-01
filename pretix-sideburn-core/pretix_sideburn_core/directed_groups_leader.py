"""
Event-scoped Directed Group Management leader UI (SID-233).
"""
from __future__ import annotations

from django import forms
from django.contrib import messages
from django.db.models import Prefetch
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import ListView

from pretix.multidomain.urlreverse import eventreverse
from pretix.presale.views.customer import CustomerRequiredMixin

from .dgm import dgm_enabled, dgm_leader_editing_closed
from .directed_group_services import (
    CLEARABLE_STATUSES, DirectedGroupServiceError, clear_slot, resend_voucher,
    retry_slot, submit_slot,
)
from .directed_group_status import get_slot_display_status
from .models import DirectedGroup, DirectedGroupSlot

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

SLOT_STATUS_LABEL_CLASS = {
    "empty": "label-default",
    "ticket_purchased": "label-success",
    "already_ticketed": "label-info",
    "approval_pending": "label-warning",
    "voucher_sent": "label-warning",
    "no_account": "label-warning",
    "voucher_expired": "label-warning",
    "denied": "label-danger",
    "ticket_canceled": "label-danger",
}


class SlotSubmitForm(forms.Form):
    name = forms.CharField(label=_("Name"), max_length=255)
    email = forms.EmailField(label=_("Email"))


def _leader_groups_qs(event, customer):
    return (
        DirectedGroup.objects.filter(event=event, leader=customer)
        .select_related("item", "variation", "category")
        .prefetch_related(
            Prefetch(
                "slots",
                queryset=DirectedGroupSlot.objects.select_related(
                    "customer", "voucher"
                ).order_by("submitted_at", "pk"),
            )
        )
        .order_by("name", "pk")
    )


def _group_editing_closed(group: DirectedGroup) -> bool:
    return dgm_leader_editing_closed(group.event, group.item_id)


def _slot_rows(group: DirectedGroup, *, editable: bool) -> list[dict]:
    rows = []
    for slot in group.slots.all():
        status = get_slot_display_status(slot)
        rows.append(
            {
                "slot": slot,
                "status": status,
                "status_label": SLOT_STATUS_LABELS.get(status, status),
                "status_label_class": SLOT_STATUS_LABEL_CLASS.get(
                    status, "label-default"
                ),
                "status_help": SLOT_STATUS_HELP.get(status, ""),
                "can_retry": editable and status == "no_account",
                "can_resend": editable and status == "voucher_expired",
                "can_clear": editable and status in CLEARABLE_STATUSES,
            }
        )
    return rows


def _leader_page_url(request):
    return eventreverse(
        request.event,
        "plugins:pretix_sideburn_core:directed_groups.leader",
    )


class DirectedGroupLeaderListView(CustomerRequiredMixin, ListView):
    template_name = "pretix_sideburn_core/directed_groups_leader/list.html"
    context_object_name = "groups"
    paginate_by = None

    def dispatch(self, request, *args, **kwargs):
        if not getattr(request, "customer", None):
            return super().dispatch(request, *args, **kwargs)
        if not _leader_groups_qs(request.event, request.customer).exists():
            raise Http404()
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return _leader_groups_qs(self.request.event, self.request.customer)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        sections = []
        for group in ctx["groups"]:
            editing_closed = _group_editing_closed(group)
            sections.append(
                {
                    "group": group,
                    "editing_closed": editing_closed,
                    "dgm_enabled": dgm_enabled(group.event, group.item_id),
                    "slots_remaining": group.slots_remaining,
                    "slot_rows": _slot_rows(group, editable=not editing_closed),
                    "submit_form": SlotSubmitForm(prefix=f"g{group.pk}")
                    if not editing_closed and group.slots_remaining
                    else None,
                }
            )
        ctx["group_sections"] = sections
        return ctx

    def post(self, request, *args, **kwargs):
        group = get_object_or_404(
            DirectedGroup.objects.filter(
                event=request.event, leader=request.customer
            ),
            pk=request.POST.get("group"),
        )
        form = SlotSubmitForm(request.POST, prefix=f"g{group.pk}")
        if not form.is_valid():
            for err in form.errors.values():
                for e in err:
                    messages.error(request, e)
            return redirect(_leader_page_url(request))
        try:
            submit_slot(
                group,
                form.cleaned_data["name"],
                form.cleaned_data["email"],
                as_leader=True,
            )
            messages.success(request, _("The assignee has been submitted."))
        except DirectedGroupServiceError as exc:
            messages.error(request, str(exc))
        return redirect(_leader_page_url(request))


class DirectedGroupLeaderSlotActionView(CustomerRequiredMixin, View):
    """POST-only slot mutations for the group leader."""

    def post(self, request, *args, **kwargs):
        group = get_object_or_404(
            DirectedGroup.objects.filter(
                event=request.event, leader=request.customer
            ),
            pk=kwargs["group_pk"],
        )
        slot = get_object_or_404(
            DirectedGroupSlot.objects.filter(group=group),
            pk=kwargs["slot_pk"],
        )
        action = kwargs["action"]
        try:
            if action == "retry":
                retry_slot(slot, as_leader=True)
                messages.success(request, _("The assignment has been retried."))
            elif action == "resend":
                resend_voucher(slot, as_leader=True)
                messages.success(request, _("The voucher has been re-sent."))
            elif action == "clear":
                clear_slot(slot, as_leader=True)
                messages.success(request, _("The slot has been cleared."))
            else:
                messages.error(request, _("Unknown action."))
        except DirectedGroupServiceError as exc:
            messages.error(request, str(exc))
        return redirect(_leader_page_url(request))
