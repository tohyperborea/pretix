from django import forms
from django.contrib import messages
from django.db import transaction
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from pretix.control.forms import ItemMultipleChoiceField
from pretix.control.permissions import EventPermissionRequiredMixin

from .equity_pricing import equity_products
from .models import DiscountGrantingMembershipRule


class MembershipDiscountForm(forms.ModelForm):
    class Meta:
        model = DiscountGrantingMembershipRule
        fields = ("label", "membership_type", "discount_percent", "products")
        field_classes = {"products": ItemMultipleChoiceField}
        widgets = {
            "products": forms.CheckboxSelectMultiple(
                attrs={"class": "scrolling-multiple-choice"}
            ),
        }

    def __init__(self, *args, event, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.event = event
        self.fields["membership_type"].queryset = event.organizer.membership_types.all()
        self.fields["products"].queryset = equity_products(event.items.all())
        self.fields["products"].help_text = _(
            "Equity pricing applies to fixed-price products in the signed-in ticket shop. "
            "Keep these products out of price-reducing vouchers and automatic promotions."
        )


class MembershipDiscountViewMixin(EventPermissionRequiredMixin):
    permission = "event.items:write"
    context_object_name = "rule"

    def get_queryset(self):
        return self.request.event.membership_discount_rules.all()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_manage_membership_types"] = self.request.user.has_organizer_permission(
            self.request.event.organizer, "organizer.settings.general:write", request=self.request,
        )
        return context

    def get_success_url(self):
        event = self.request.event
        return reverse(
            "plugins:pretix_sideburn_core:membership_discounts",
            kwargs={"organizer": event.organizer.slug, "event": event.slug},
        )

    def log_rule_action(self, action):
        rule = self.object
        self.request.event.log_action(
            action,
            user=self.request.user,
            data={
                "rule": rule.pk,
                "label": rule.label,
                "membership_type": rule.membership_type_id,
                "discount_percent": str(rule.discount_percent),
                "products": list(rule.products.values_list("pk", flat=True).order_by("pk")),
            },
        )


class MembershipDiscountListView(MembershipDiscountViewMixin, ListView):
    context_object_name = "rules"
    template_name = "pretix_sideburn_core/membership_discount_config.html"

    def get_queryset(self):
        return (
            super().get_queryset()
            .select_related("membership_type")
            .prefetch_related("products")
            .order_by("label", "pk")
        )


class MembershipDiscountFormMixin(MembershipDiscountViewMixin):
    form_class = MembershipDiscountForm
    template_name = "pretix_sideburn_core/membership_discount_form.html"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "event": self.request.event}

    @transaction.atomic
    def form_valid(self, form):
        response = super().form_valid(form)
        if form.has_changed():
            self.log_rule_action(self.log_action_type)
        messages.success(self.request, self.success_message)
        return response


class MembershipDiscountCreateView(MembershipDiscountFormMixin, CreateView):
    log_action_type = "pretix_sideburn_core.membership_discount.added"
    success_message = _("The equity discount has been created.")


class MembershipDiscountUpdateView(MembershipDiscountFormMixin, UpdateView):
    log_action_type = "pretix_sideburn_core.membership_discount.changed"
    success_message = _("Your changes have been saved.")


class MembershipDiscountDeleteView(MembershipDiscountViewMixin, DeleteView):
    template_name = "pretix_sideburn_core/membership_discount_delete.html"
    http_method_names = ["get", "post", "head", "options"]

    @transaction.atomic
    def form_valid(self, form):
        self.log_rule_action("pretix_sideburn_core.membership_discount.deleted")
        response = super().form_valid(form)
        messages.success(self.request, _("The equity discount has been deleted."))
        return response
