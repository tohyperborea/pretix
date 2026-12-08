from django import forms
from django.utils.translation import gettext_lazy as _
from i18nfield.forms import I18nForm, I18nFormField, I18nTextInput

from pretix.base.forms import I18nMarkdownTextarea
from pretix.base.services.placeholders import FormPlaceholderMixin
from pretix.control.forms import SplitDateTimeField, SplitDateTimePickerWidget

from ..dgm import (
    dgm_enabled, dgm_leader_deadline, dgm_mail_subject, dgm_mail_text,
    set_dgm_enabled, set_dgm_leader_deadline, set_dgm_mail_subject, set_dgm_mail_text,
)


class ItemDirectedGroupsForm(FormPlaceholderMixin, I18nForm):
    """Per-product DGM enable, deadline, and voucher email, on the product edit page."""

    title = _("Directed groups")

    enabled = forms.BooleanField(
        label=_("Enable DGM for this ticket"),
        required=False,
        help_text=_(
            "When enabled, admins can create directed groups for this product and "
            "leaders can assign slots to customers."
        ),
    )
    leader_deadline = SplitDateTimeField(
        label=_("DGM leader deadline"),
        required=False,
        help_text=_(
            "After this date and time, group leaders can no longer change slot "
            "assignments for this product. Admins keep full control. Leave empty "
            "for no deadline."
        ),
        widget=SplitDateTimePickerWidget(),
    )
    mail_subject = I18nFormField(
        label=_("Voucher email subject"),
        required=False,
        widget=I18nTextInput,
    )
    mail_text = I18nFormField(
        label=_("Voucher email text"),
        required=False,
        widget=I18nMarkdownTextarea,
    )

    def __init__(self, *args, event, item, **kwargs):
        self.event = event
        self.item = item
        kwargs["locales"] = event.settings.get("locales")
        super().__init__(*args, **kwargs)
        self.fields["enabled"].initial = dgm_enabled(event, item.pk)
        self.fields["leader_deadline"].initial = dgm_leader_deadline(event, item.pk)
        self.fields["mail_subject"].initial = dgm_mail_subject(event, item.pk)
        self.fields["mail_text"].initial = dgm_mail_text(event, item.pk)
        self._set_field_placeholders(
            "mail_subject", ["event", "voucher", "directed_group_slot"]
        )
        self._set_field_placeholders(
            "mail_text", ["event", "voucher", "directed_group_slot"], rich=True
        )

    def save(self):
        set_dgm_enabled(self.event, self.item.pk, self.cleaned_data["enabled"])
        set_dgm_leader_deadline(
            self.event, self.item.pk, self.cleaned_data.get("leader_deadline")
        )
        set_dgm_mail_subject(
            self.event, self.item.pk, self.cleaned_data.get("mail_subject")
        )
        set_dgm_mail_text(self.event, self.item.pk, self.cleaned_data.get("mail_text"))
