"""
Event-scoped Directed Group Management admin UI (SID-232).
"""
from __future__ import annotations

from django import forms
from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _, ngettext
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView
from django_scopes.forms import SafeModelChoiceField

from pretix.base.models import Customer, ItemVariation, Order, OrderPosition
from pretix.control.forms.widgets import Select2
from pretix.control.permissions import organizer_permission_required
from pretix.helpers.compat import CompatDeleteView

from .denylist import (
    DenylistPermissionRequiredMixin, customer_select2_response,
    customer_select_label, require_customers_read,
)
from .dgm import dgm_enabled, dgm_enabled_items
from .directed_group_services import (
    CLEARABLE_STATUSES, DirectedGroupServiceError, approve_slot, clear_slot,
    reject_slot, resend_voucher, retry_slot, submit_slot,
)
from .directed_group_status import get_slot_display_status
from .models import DirectedGroup, DirectedGroupCategory, DirectedGroupSlot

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

# Slot status chips: orange = leader must act; yellow = someone else must act
# (admin / assignee); green / blue = settled; red = failed / canceled.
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


def _can_write_dgm(request):
    return request.user.has_organizer_permission(
        request.organizer, "organizer.sideburn_denylist:write", request=request
    )


def _group_slot_stats(group, *, statuses=None):
    """Summary for admin lists: ticketed = ticket_purchased only; total = slot_count."""
    if statuses is None:
        statuses = [get_slot_display_status(slot) for slot in group.slots.all()]
    ticketed = sum(1 for status in statuses if status == "ticket_purchased")
    return {
        "ticketed": ticketed,
        "slot_count": group.slot_count,
    }


def _slot_rows(group):
    slots = list(
        group.slots.select_related("customer", "voucher", "decided_by").order_by(
            "submitted_at", "pk"
        )
    )
    rows = []
    for slot in slots:
        status = get_slot_display_status(slot)
        rows.append(
            {
                "slot": slot,
                "status": status,
                "status_label": SLOT_STATUS_LABELS.get(status, status),
                "status_label_class": SLOT_STATUS_LABEL_CLASS.get(
                    status, "label-default"
                ),
                "can_approve": status == "approval_pending",
                "can_reject": status == "approval_pending",
                "can_retry": status == "no_account",
                "can_edit": status == "no_account",
                "can_resend": status == "voucher_expired",
                "can_clear": status in CLEARABLE_STATUSES,
            }
        )
    return rows


def _safe_next_url(request, fallback):
    """Allow same-site relative redirects from a ``next`` POST/GET param."""
    candidate = request.POST.get("next") or request.GET.get("next") or ""
    if candidate.startswith("/") and not candidate.startswith("//"):
        return candidate
    return fallback


def _category_url(request, category):
    return reverse(
        "plugins:pretix_sideburn_core:directed_groups.category",
        kwargs={**_event_kwargs(request), "pk": category.pk},
    )


def _event_kwargs(request):
    return {
        "organizer": request.event.organizer.slug,
        "event": request.event.slug,
    }


def _groups_list_url(request):
    return reverse(
        "plugins:pretix_sideburn_core:directed_groups",
        kwargs=_event_kwargs(request),
    )


def _approvals_url(request):
    return reverse(
        "plugins:pretix_sideburn_core:directed_groups.approvals",
        kwargs=_event_kwargs(request),
    )


def _pending_approval_count(event):
    return DirectedGroupSlot.objects.filter(
        group__event=event,
        decision=DirectedGroupSlot.DECISION_PENDING,
    ).count()


def _leader_select2_widget(event):
    return Select2(
        attrs={
            "data-model-select2": "generic",
            "data-select2-url": reverse(
                "plugins:pretix_sideburn_core:directed_groups.customers.select2",
                kwargs={
                    "organizer": event.organizer.slug,
                    "event": event.slug,
                },
            ),
        }
    )


def _leader_has_group_slot(group: DirectedGroup, leader) -> bool:
    """True if ``leader`` already occupies a slot in ``group`` (by customer or email)."""
    if leader is None:
        return False
    email = (leader.email or "").strip()
    q = Q(customer=leader)
    if email:
        q |= Q(email__iexact=email)
    return group.slots.filter(q).exists()


def _leader_ticketed_group_pks(groups) -> set[int]:
    """
    Return PKs of groups whose leader holds a non-canceled *paid* position for the
    group product (and variation when set). One query for the whole list.
    """
    candidates = [g for g in groups if g.leader_id]
    if not candidates:
        return set()

    event_id = candidates[0].event_id
    leader_ids = {g.leader_id for g in candidates}
    emails = {
        (g.leader.email or "").strip().lower()
        for g in candidates
        if g.leader and (g.leader.email or "").strip()
    }

    identity = Q(order__customer_id__in=leader_ids)
    if emails:
        identity |= Q(attendee_email__in=emails) | Q(order__email__in=emails)

    positions = OrderPosition.objects.filter(
        order__event_id=event_id,
        item_id__in={g.item_id for g in candidates},
        canceled=False,
        order__status=Order.STATUS_PAID,
    ).filter(identity).values_list(
        "order__customer_id",
        "attendee_email",
        "order__email",
        "item_id",
        "variation_id",
    )

    rows = list(positions)
    ticketed = set()
    for group in candidates:
        email = (group.leader.email or "").strip().lower() if group.leader else ""
        for customer_id, attendee_email, order_email, item_id, variation_id in rows:
            if item_id != group.item_id:
                continue
            if group.variation_id and variation_id != group.variation_id:
                continue
            if customer_id == group.leader_id:
                ticketed.add(group.pk)
                break
            if not email:
                continue
            for raw in (attendee_email, order_email):
                if raw and raw.strip().lower() == email:
                    ticketed.add(group.pk)
                    break
            else:
                continue
            break
    return ticketed


def _leader_has_ticket(group: DirectedGroup) -> bool:
    """True if the leader holds a non-canceled paid position for the group product."""
    return group.pk in _leader_ticketed_group_pks([group])


def _slot_customer_choices(group: DirectedGroup) -> list[dict]:
    """Unique customer Select2 options from assignees who already have accounts."""
    seen = set()
    choices = []
    for slot in group.slots.all():
        customer = slot.customer
        if customer is None or customer.pk in seen:
            continue
        seen.add(customer.pk)
        choices.append(
            {"id": customer.pk, "text": customer_select_label(customer)}
        )
    return choices


def _try_submit_leader_slot(request, group, leader) -> bool:
    """
    Ensure the leader has a slot when requested (admin path, ``as_leader=False``).

    1. Leader already has a slot → no-op (success).
    2. No empty slot → error message, no create.
    3. Otherwise create a slot for the leader.

    Leader assignment itself is not rolled back on failure.
    Returns True if a new slot was created.
    """
    if leader is None:
        return False
    if _leader_has_group_slot(group, leader):
        return False
    if group.slots_remaining < 1:
        messages.error(
            request,
            _(
                "This group has no empty slots. Choose a leader who already has a "
                "slot, or free a slot first."
            ),
        )
        return False
    email = (leader.email or "").strip()
    if not email:
        messages.warning(
            request,
            _("The leader has no email address, so no slot was submitted."),
        )
        return False
    name = (leader.name or "").strip() or email
    try:
        submit_slot(group, name, email, as_leader=False, user=request.user)
    except DirectedGroupServiceError as exc:
        messages.error(request, str(exc))
        return False
    messages.success(request, _("A slot has been submitted for the leader."))
    return True


@organizer_permission_required("organizer.sideburn_denylist:write")
def dgm_customer_select2(request, **kwargs):
    require_customers_read(request)
    return customer_select2_response(request)


class DgmAdminMixin(DenylistPermissionRequiredMixin):
    """Organizer denylist permission on event-scoped DGM admin views."""

    def get_success_url(self):
        return _groups_list_url(self.request)


class DirectedGroupLeaderChoiceField(SafeModelChoiceField):
    def label_from_instance(self, obj):
        return customer_select_label(obj)


class DirectedGroupForm(forms.ModelForm):
    reserve_leader_slot = forms.BooleanField(
        label=_("Also send the leader a ticket"),
        required=False,
        initial=True,
    )

    class Meta:
        model = DirectedGroup
        fields = ["name", "item", "variation", "category", "leader", "slot_count"]
        field_classes = {
            "item": SafeModelChoiceField,
            "variation": SafeModelChoiceField,
            "category": SafeModelChoiceField,
            "leader": DirectedGroupLeaderChoiceField,
        }

    def __init__(self, *args, event=None, **kwargs):
        self.event = event
        super().__init__(*args, **kwargs)
        enabled = dgm_enabled_items(event)
        enabled_ids = [i.pk for i in enabled]
        self.fields["item"].queryset = event.items.filter(pk__in=enabled_ids).order_by(
            "position", "id"
        )
        self.fields["item"].empty_label = None
        if not enabled_ids:
            self.fields["item"].help_text = _(
                "Enable Directed Group Management on a product first."
            )

        self.fields["category"].queryset = event.directed_group_categories.order_by(
            "name"
        )
        self.fields["category"].required = False
        self.fields["variation"].queryset = ItemVariation.objects.filter(
            item_id__in=enabled_ids
        ).select_related("item")
        self.fields["variation"].required = False

        self.fields["leader"].queryset = event.organizer.customers.all()
        self.fields["leader"].required = False
        self.fields["leader"].widget = _leader_select2_widget(event)
        self.fields["leader"].widget.choices = self.fields["leader"].choices

        # Keep field after leader in the rendered form
        self.order_fields(
            ["name", "item", "variation", "category", "leader", "reserve_leader_slot", "slot_count"]
        )

    def clean(self):
        cleaned = super().clean()
        item = cleaned.get("item")
        variation = cleaned.get("variation")
        if item and not dgm_enabled(self.event, item.pk):
            self.add_error(
                "item",
                _("Select a product with Directed Group Management enabled."),
            )
        if item and variation and variation.item_id != item.pk:
            self.add_error("variation", _("Select a variation of the chosen product."))
        leader = cleaned.get("leader")
        if leader and leader.organizer_id != self.event.organizer_id:
            self.add_error("leader", _("Select a customer from this organizer."))
        return cleaned

    def clean_item(self):
        item = self.cleaned_data["item"]
        if item.event_id != self.event.pk:
            raise forms.ValidationError(_("Select a product from this event."))
        return item

    def clean_slot_count(self):
        slot_count = self.cleaned_data["slot_count"]
        if self.instance.pk:
            used = self.instance.slots.count()
            if slot_count < used:
                raise forms.ValidationError(
                    _(
                        "Slot count cannot be lower than the %(count)d slots already assigned."
                    )
                    % {"count": used}
                )
        return slot_count


class SetLeaderForm(forms.Form):
    """Assign a leader from the list-page quick-add modal (leader required)."""

    leader = DirectedGroupLeaderChoiceField(
        label=_("Leader"),
        required=True,
        queryset=Customer.objects.none(),
    )
    reserve_leader_slot = forms.BooleanField(
        label=_("Also send the leader a ticket"),
        required=False,
        initial=True,
    )

    def __init__(self, *args, event=None, **kwargs):
        self.event = event
        super().__init__(*args, **kwargs)
        self.fields["leader"].queryset = event.organizer.customers.all()
        self.fields["leader"].widget = _leader_select2_widget(event)
        self.fields["leader"].widget.choices = self.fields["leader"].choices

    def clean_leader(self):
        leader = self.cleaned_data.get("leader")
        if leader and leader.organizer_id != self.event.organizer_id:
            raise forms.ValidationError(_("Select a customer from this organizer."))
        return leader


class SlotSubmitForm(forms.Form):
    name = forms.CharField(label=_("Submitted name"), max_length=255)
    email = forms.EmailField(label=_("Email"))


class SlotSubmitCustomerForm(forms.Form):
    customer = DirectedGroupLeaderChoiceField(
        label=_("Customer"),
        required=True,
        queryset=Customer.objects.none(),
    )

    def __init__(self, *args, event=None, **kwargs):
        self.event = event
        super().__init__(*args, **kwargs)
        self.fields["customer"].queryset = event.organizer.customers.all()
        self.fields["customer"].widget = _leader_select2_widget(event)
        self.fields["customer"].widget.choices = self.fields["customer"].choices

    def clean_customer(self):
        customer = self.cleaned_data.get("customer")
        if customer and customer.organizer_id != self.event.organizer_id:
            raise forms.ValidationError(_("Select a customer from this organizer."))
        return customer


class DirectedGroupListView(DgmAdminMixin, ListView):
    model = DirectedGroup
    template_name = "pretix_sideburn_core/directed_groups/list.html"
    permission = "organizer.sideburn_denylist:read"
    context_object_name = "groups"
    paginate_by = None

    def get_queryset(self):
        return (
            DirectedGroup.objects.filter(event=self.request.event)
            .select_related("item", "variation", "category", "leader")
            .prefetch_related(
                Prefetch(
                    "slots",
                    queryset=DirectedGroupSlot.objects.select_related(
                        "customer", "voucher"
                    ),
                )
            )
            .annotate(
                pending_count=Count(
                    "slots",
                    filter=Q(slots__decision=DirectedGroupSlot.DECISION_PENDING),
                )
            )
            .order_by("-pending_count", "name", "pk")
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        categories = list(
            self.request.event.directed_group_categories.order_by("name")
        )
        by_category = {category.pk: [] for category in categories}
        uncategorized = []
        set_leader_meta = {}
        leader_ticketed = _leader_ticketed_group_pks(ctx["groups"])
        for group in ctx["groups"]:
            group.slot_stats = _group_slot_stats(group)
            group.leader_ticketed = group.pk in leader_ticketed
            if group.category_id in by_category:
                by_category[group.category_id].append(group)
            else:
                uncategorized.append(group)
            if not group.leader_id:
                set_leader_meta[str(group.pk)] = {
                    "slots_remaining": group.slots_remaining,
                    "slot_customers": _slot_customer_choices(group),
                }
        ctx["group_sections"] = [
            {"category": category, "groups": by_category[category.pk]}
            for category in categories
        ]
        ctx["uncategorized_groups"] = uncategorized
        ctx["can_write"] = _can_write_dgm(self.request)
        ctx["active_tab"] = "groups"
        ctx["pending_approval_count"] = _pending_approval_count(self.request.event)
        if ctx["can_write"]:
            ctx["set_leader_form"] = SetLeaderForm(event=self.request.event)
            ctx["next_url"] = _groups_list_url(self.request)
            ctx["set_leader_meta"] = set_leader_meta
        return ctx


class DirectedGroupApprovalsView(DgmAdminMixin, ListView):
    """Flat queue of slots awaiting admin approval (SID-245)."""

    model = DirectedGroupSlot
    template_name = "pretix_sideburn_core/directed_groups/approvals.html"
    permission = "organizer.sideburn_denylist:read"
    context_object_name = "slots"
    paginate_by = None

    def get_queryset(self):
        return (
            DirectedGroupSlot.objects.filter(
                group__event=self.request.event,
                decision=DirectedGroupSlot.DECISION_PENDING,
            )
            .select_related(
                "group",
                "group__category",
                "group__item",
                "group__variation",
                "customer",
            )
            .order_by("group__name", "email", "pk")
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["can_write"] = _can_write_dgm(self.request)
        ctx["active_tab"] = "approvals"
        ctx["pending_approval_count"] = len(ctx["slots"])
        ctx["next_url"] = _approvals_url(self.request)
        return ctx


class DirectedGroupBulkDecisionView(DgmAdminMixin, View):
    """Bulk approve/reject pending slots from the approvals queue."""

    permission = "organizer.sideburn_denylist:write"

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        redirect_to = _safe_next_url(request, _approvals_url(request))
        if action not in ("approve", "reject"):
            messages.error(request, _("Unknown action."))
            return redirect(redirect_to)

        raw_ids = request.POST.getlist("slot_ids")
        slot_ids = []
        for raw in raw_ids:
            try:
                slot_ids.append(int(raw))
            except (TypeError, ValueError):
                continue

        slots = list(
            DirectedGroupSlot.objects.filter(
                group__event=request.event,
                decision=DirectedGroupSlot.DECISION_PENDING,
                pk__in=slot_ids,
            ).select_related("group", "customer")
        )

        ok = 0
        failed = 0
        for slot in slots:
            try:
                if action == "approve":
                    approve_slot(slot, user=request.user)
                else:
                    reject_slot(slot, user=request.user)
                ok += 1
            except DirectedGroupServiceError as exc:
                failed += 1
                messages.error(request, str(exc))

        if action == "approve":
            if ok:
                messages.success(
                    request,
                    ngettext(
                        "Approved {count} assignment.",
                        "Approved {count} assignments.",
                        ok,
                    ).format(count=ok),
                )
        elif ok:
            messages.success(
                request,
                ngettext(
                    "Rejected {count} assignment.",
                    "Rejected {count} assignments.",
                    ok,
                ).format(count=ok),
            )

        if failed and not ok:
            messages.error(
                request,
                _("No assignments could be updated."),
            )
        return redirect(redirect_to)


class DirectedGroupCreateView(DgmAdminMixin, CreateView):
    model = DirectedGroup
    form_class = DirectedGroupForm
    template_name = "pretix_sideburn_core/directed_groups/form.html"
    permission = "organizer.sideburn_denylist:write"
    context_object_name = "group"

    def _redirect_if_no_dgm_products(self):
        if dgm_enabled_items(self.request.event):
            return None
        messages.warning(
            self.request,
            _(
                "Enable Directed Group Management on a product before creating a directed group."
            ),
        )
        return redirect(_groups_list_url(self.request))

    def get(self, request, *args, **kwargs):
        blocked = self._redirect_if_no_dgm_products()
        if blocked is not None:
            return blocked
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        blocked = self._redirect_if_no_dgm_products()
        if blocked is not None:
            return blocked
        return super().post(request, *args, **kwargs)

    def get_initial(self):
        initial = super().get_initial()
        initial.setdefault("slot_count", 1)
        category_id = self.request.GET.get("category")
        if category_id:
            category = (
                self.request.event.directed_group_categories.filter(pk=category_id)
                .first()
            )
            if category is not None:
                initial["category"] = category
        return initial

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["event"] = self.request.event
        return kwargs

    def get_success_url(self):
        return reverse(
            "plugins:pretix_sideburn_core:directed_groups.detail",
            kwargs={**_event_kwargs(self.request), "pk": self.object.pk},
        )

    @transaction.atomic
    def form_valid(self, form):
        form.instance.event = self.request.event
        form.instance.created_by = self.request.user
        response = super().form_valid(form)
        self.request.event.log_action(
            "pretix_sideburn_core.directed_group.added",
            user=self.request.user,
            data={
                "group": form.instance.pk,
                "name": form.instance.name,
                "item": form.instance.item_id,
                "slot_count": form.instance.slot_count,
            },
        )
        messages.success(self.request, _("The directed group has been created."))
        if form.cleaned_data.get("reserve_leader_slot"):
            _try_submit_leader_slot(
                self.request, form.instance, form.cleaned_data.get("leader")
            )
        return response


class DirectedGroupUpdateView(DgmAdminMixin, UpdateView):
    model = DirectedGroup
    form_class = DirectedGroupForm
    template_name = "pretix_sideburn_core/directed_groups/form.html"
    permission = "organizer.sideburn_denylist:write"
    context_object_name = "group"

    def get_queryset(self):
        return DirectedGroup.objects.filter(event=self.request.event)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["event"] = self.request.event
        return kwargs

    def get_success_url(self):
        return reverse(
            "plugins:pretix_sideburn_core:directed_groups.detail",
            kwargs={**_event_kwargs(self.request), "pk": self.object.pk},
        )

    @transaction.atomic
    def form_valid(self, form):
        leader_changed = "leader" in form.changed_data
        response = super().form_valid(form)
        if form.has_changed():
            self.request.event.log_action(
                "pretix_sideburn_core.directed_group.changed",
                user=self.request.user,
                data={
                    "group": form.instance.pk,
                    "name": form.instance.name,
                    "item": form.instance.item_id,
                    "slot_count": form.instance.slot_count,
                },
            )
        messages.success(self.request, _("Your changes have been saved."))
        if leader_changed and form.cleaned_data.get("reserve_leader_slot"):
            _try_submit_leader_slot(
                self.request, form.instance, form.cleaned_data.get("leader")
            )
        return response


class DirectedGroupSetLeaderView(DgmAdminMixin, View):
    """POST-only: assign a leader from the list-page quick-add modal."""

    permission = "organizer.sideburn_denylist:write"

    def post(self, request, *args, **kwargs):
        group = get_object_or_404(
            DirectedGroup.objects.filter(event=request.event),
            pk=kwargs["pk"],
        )
        redirect_to = _safe_next_url(request, _groups_list_url(request))
        form = SetLeaderForm(request.POST, event=request.event)
        if not form.is_valid():
            for err in form.errors.values():
                for e in err:
                    messages.error(request, e)
            return redirect(redirect_to)

        leader = form.cleaned_data["leader"]
        if group.slots_remaining < 1 and not _leader_has_group_slot(group, leader):
            messages.error(
                request,
                _(
                    "This group has no empty slots. Choose a leader who already has a "
                    "slot, or free a slot first."
                ),
            )
            return redirect(redirect_to)

        previous_leader_id = group.leader_id
        group.leader = leader
        group.save(update_fields=["leader"])
        if previous_leader_id != group.leader_id:
            request.event.log_action(
                "pretix_sideburn_core.directed_group.changed",
                user=request.user,
                data={
                    "group": group.pk,
                    "leader": group.leader_id,
                },
            )
        messages.success(request, _("The group leader has been updated."))
        if form.cleaned_data.get("reserve_leader_slot"):
            _try_submit_leader_slot(request, group, leader)
        return redirect(redirect_to)


class DirectedGroupDeleteView(DgmAdminMixin, CompatDeleteView):
    model = DirectedGroup
    template_name = "pretix_sideburn_core/directed_groups/delete.html"
    permission = "organizer.sideburn_denylist:write"
    context_object_name = "group"

    def get_queryset(self):
        return DirectedGroup.objects.filter(event=self.request.event)

    @transaction.atomic
    def form_valid(self, form):
        data = {
            "group": self.object.pk,
            "name": self.object.name,
            "item": self.object.item_id,
        }
        self.request.event.log_action(
            "pretix_sideburn_core.directed_group.deleted",
            user=self.request.user,
            data=data,
        )
        messages.success(self.request, _("The directed group has been deleted."))
        return super().form_valid(form)


class DirectedGroupDetailView(DgmAdminMixin, DetailView):
    model = DirectedGroup
    template_name = "pretix_sideburn_core/directed_groups/detail.html"
    permission = "organizer.sideburn_denylist:read"
    context_object_name = "group"

    def get_queryset(self):
        return DirectedGroup.objects.filter(event=self.request.event).select_related(
            "item", "variation", "category", "leader"
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["slot_rows"] = _slot_rows(self.object)
        ctx["slot_stats"] = _group_slot_stats(
            self.object,
            statuses=[row["status"] for row in ctx["slot_rows"]],
        )
        ctx["can_write"] = _can_write_dgm(self.request)
        ctx["next_url"] = reverse(
            "plugins:pretix_sideburn_core:directed_groups.detail",
            kwargs={**_event_kwargs(self.request), "pk": self.object.pk},
        )
        if ctx["can_write"]:
            ctx["slot_submit_form"] = SlotSubmitForm()
            ctx["slot_submit_customer_form"] = SlotSubmitCustomerForm(
                event=self.request.event
            )
        return ctx


class DirectedGroupCategoryDetailView(DgmAdminMixin, DetailView):
    """Category page: groups as collapsible sections, slots as table rows."""

    model = DirectedGroupCategory
    template_name = "pretix_sideburn_core/directed_groups/category.html"
    permission = "organizer.sideburn_denylist:read"
    context_object_name = "category"

    def get_queryset(self):
        return DirectedGroupCategory.objects.filter(event=self.request.event)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        groups = list(
            DirectedGroup.objects.filter(
                event=self.request.event, category=self.object
            )
            .select_related("item", "variation", "leader")
            .prefetch_related(
                Prefetch(
                    "slots",
                    queryset=DirectedGroupSlot.objects.select_related(
                        "customer", "voucher", "decided_by"
                    ),
                )
            )
            .annotate(
                pending_count=Count(
                    "slots",
                    filter=Q(slots__decision=DirectedGroupSlot.DECISION_PENDING),
                )
            )
            .order_by("-pending_count", "name", "pk")
        )
        sections = []
        for group in groups:
            slot_rows = _slot_rows(group)
            group.slot_stats = _group_slot_stats(
                group, statuses=[row["status"] for row in slot_rows]
            )
            sections.append({"group": group, "slot_rows": slot_rows})
        ctx["group_sections"] = sections
        ctx["can_write"] = _can_write_dgm(self.request)
        ctx["next_url"] = _category_url(self.request, self.object)
        if ctx["can_write"]:
            ctx["slot_submit_form"] = SlotSubmitForm()
            ctx["slot_submit_customer_form"] = SlotSubmitCustomerForm(
                event=self.request.event
            )
        return ctx


class DirectedGroupSlotActionView(DgmAdminMixin, View):
    """POST-only slot mutations on a group detail or category page."""

    permission = "organizer.sideburn_denylist:write"

    def get_group(self):
        return get_object_or_404(
            DirectedGroup.objects.filter(event=self.request.event),
            pk=self.kwargs["pk"],
        )

    def get_slot(self, group):
        return get_object_or_404(
            DirectedGroupSlot.objects.filter(group=group),
            pk=self.kwargs["slot_pk"],
        )

    def detail_url(self, group):
        return reverse(
            "plugins:pretix_sideburn_core:directed_groups.detail",
            kwargs={**_event_kwargs(self.request), "pk": group.pk},
        )

    def redirect_url(self, group):
        return _safe_next_url(self.request, self.detail_url(group))

    def post(self, request, *args, **kwargs):
        group = self.get_group()
        action = self.kwargs["action"]
        try:
            if action == "submit":
                form = SlotSubmitForm(request.POST)
                if not form.is_valid():
                    for err in form.errors.values():
                        for e in err:
                            messages.error(request, e)
                    return redirect(self.redirect_url(group))
                submit_slot(
                    group,
                    form.cleaned_data["name"],
                    form.cleaned_data["email"],
                    as_leader=False,
                    user=request.user,
                )
                messages.success(request, _("The assignee has been submitted."))
            elif action == "submit_customer":
                form = SlotSubmitCustomerForm(request.POST, event=request.event)
                if not form.is_valid():
                    for err in form.errors.values():
                        for e in err:
                            messages.error(request, e)
                    return redirect(self.redirect_url(group))
                customer = form.cleaned_data["customer"]
                email = (customer.email or "").strip()
                if not email:
                    messages.error(
                        request,
                        _("This customer has no email address."),
                    )
                    return redirect(self.redirect_url(group))
                name = (customer.name or "").strip() or email
                submit_slot(
                    group,
                    name,
                    email,
                    as_leader=False,
                    user=request.user,
                )
                messages.success(request, _("The assignee has been submitted."))
            else:
                slot = self.get_slot(group)
                if action == "approve":
                    approve_slot(slot, user=request.user)
                    messages.success(request, _("The assignment has been approved."))
                elif action == "reject":
                    reject_slot(slot, user=request.user)
                    messages.success(request, _("The assignment has been rejected."))
                elif action == "retry":
                    retry_slot(slot, as_leader=False, user=request.user)
                    messages.success(request, _("The assignment has been retried."))
                elif action == "resend":
                    resend_voucher(slot, as_leader=False, user=request.user)
                    messages.success(request, _("The voucher has been re-sent."))
                elif action == "clear":
                    clear_slot(slot, as_leader=False)
                    messages.success(request, _("The slot has been cleared."))
                elif action == "edit":
                    form = SlotSubmitForm(request.POST)
                    if not form.is_valid():
                        for err in form.errors.values():
                            for e in err:
                                messages.error(request, e)
                        return redirect(self.redirect_url(group))
                    with transaction.atomic():
                        clear_slot(slot, as_leader=False)
                        submit_slot(
                            group,
                            form.cleaned_data["name"],
                            form.cleaned_data["email"],
                            as_leader=False,
                            user=request.user,
                        )
                    messages.success(request, _("The assignment has been updated."))
                else:
                    messages.error(request, _("Unknown action."))
        except DirectedGroupServiceError as exc:
            messages.error(request, str(exc))
        return redirect(self.redirect_url(group))


class CategoryAddView(DgmAdminMixin, View):
    permission = "organizer.sideburn_denylist:write"

    def post(self, request, *args, **kwargs):
        name = (request.POST.get("name") or "").strip()
        if not name:
            messages.error(request, _("Enter a category name."))
            return redirect(_groups_list_url(request))
        if request.event.directed_group_categories.filter(name__iexact=name).exists():
            messages.error(request, _("A category with this name already exists."))
            return redirect(_groups_list_url(request))
        category = DirectedGroupCategory.objects.create(event=request.event, name=name)
        request.event.log_action(
            "pretix_sideburn_core.directed_group_category.added",
            user=request.user,
            data={"category": category.pk, "name": category.name},
        )
        messages.success(request, _("The category has been created."))
        return redirect(_groups_list_url(request))


class CategoryRenameView(DgmAdminMixin, View):
    permission = "organizer.sideburn_denylist:write"

    def post(self, request, *args, **kwargs):
        category = get_object_or_404(
            DirectedGroupCategory.objects.filter(event=request.event),
            pk=kwargs["pk"],
        )
        name = (request.POST.get("name") or "").strip()
        if not name:
            messages.error(request, _("Enter a category name."))
            return redirect(_groups_list_url(request))
        if (
            request.event.directed_group_categories.filter(name__iexact=name)
            .exclude(pk=category.pk)
            .exists()
        ):
            messages.error(request, _("A category with this name already exists."))
            return redirect(_groups_list_url(request))
        old_name = category.name
        category.name = name
        category.save(update_fields=["name"])
        request.event.log_action(
            "pretix_sideburn_core.directed_group_category.changed",
            user=request.user,
            data={
                "category": category.pk,
                "old_name": old_name,
                "name": category.name,
            },
        )
        messages.success(request, _("The category has been renamed."))
        return redirect(_groups_list_url(request))


class CategoryDeleteView(DgmAdminMixin, View):
    permission = "organizer.sideburn_denylist:write"

    def post(self, request, *args, **kwargs):
        category = get_object_or_404(
            DirectedGroupCategory.objects.filter(event=request.event),
            pk=kwargs["pk"],
        )
        data = {"category": category.pk, "name": category.name}
        category.delete()
        request.event.log_action(
            "pretix_sideburn_core.directed_group_category.deleted",
            user=request.user,
            data=data,
        )
        messages.success(request, _("The category has been deleted."))
        return redirect(_groups_list_url(request))
