"""
Event-scoped Directed Group Management assignee provenance UI (SID-234).
"""
from __future__ import annotations

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import TemplateView

from pretix.multidomain.urlreverse import eventreverse
from pretix.presale.views import EventViewMixin
from pretix.presale.views.customer import CustomerRequiredMixin

from .directed_group_services import (
    DirectedGroupServiceError, assignee_slots_for_event,
    find_ticketed_sibling_for_claim, swap_eligible_pairs_for_event,
    swap_slot_provenance,
)
from .directed_group_status import (
    SLOT_STATUS_LABEL_CLASS, SLOT_STATUS_LABELS, get_slot_display_status,
)
from .models import DirectedGroupSlot


def _assignee_page_url(request):
    return eventreverse(
        request.event,
        "plugins:pretix_sideburn_core:directed_groups.assignee",
    )


def _claimable_already_pks(event, customer) -> dict[int, DirectedGroupSlot]:
    """Map already_ticketed slot pk → ticketed sibling for swap-eligible pairs."""
    claimable = {}
    for pair in swap_eligible_pairs_for_event(event, customer):
        for already in pair["already"]:
            claimable[already.pk] = pair["ticketed"]
    return claimable


class DirectedGroupAssigneeListView(EventViewMixin, CustomerRequiredMixin, TemplateView):
    """EventViewMixin so URL event/organizer slugs don't shadow request.event."""

    template_name = "pretix_sideburn_core/directed_groups_assignee/list.html"

    def dispatch(self, request, *args, **kwargs):
        if not getattr(request, "customer", None):
            return super().dispatch(request, *args, **kwargs)
        if not assignee_slots_for_event(request.event, request.customer).exists():
            raise Http404()
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        customer = self.request.customer
        claimable = _claimable_already_pks(self.request.event, customer)
        rows = []
        for slot in assignee_slots_for_event(self.request.event, customer):
            status = get_slot_display_status(slot)
            ticketed = claimable.get(slot.pk)
            rows.append(
                {
                    "slot": slot,
                    "group": slot.group,
                    "status": status,
                    "status_label": SLOT_STATUS_LABELS.get(status, status),
                    "status_label_class": SLOT_STATUS_LABEL_CLASS.get(
                        status, "label-default"
                    ),
                    "can_claim": ticketed is not None,
                    "current_source_group": ticketed.group if ticketed else None,
                }
            )
        ctx["slot_rows"] = rows
        ctx["has_claimable"] = bool(claimable)
        return ctx


class DirectedGroupAssigneeClaimView(CustomerRequiredMixin, View):
    """POST-only: claim provenance onto an already_ticketed slot."""

    def post(self, request, *args, **kwargs):
        slot = get_object_or_404(
            DirectedGroupSlot.objects.filter(group__event=request.event).select_related(
                "group", "group__event", "voucher", "customer"
            ),
            pk=kwargs["slot_pk"],
        )
        try:
            ticketed = find_ticketed_sibling_for_claim(slot, request.customer)
            swap_slot_provenance(ticketed, slot, customer=request.customer)
            messages.success(
                request,
                _("Your ticket is now sourced from {group}.").format(group=slot.group.name),
            )
        except DirectedGroupServiceError as exc:
            messages.error(request, str(exc))
        return redirect(_assignee_page_url(request))
