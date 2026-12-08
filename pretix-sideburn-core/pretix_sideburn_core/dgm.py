"""
Per-product Directed Group Management (DGM) settings helpers.
"""
from __future__ import annotations

from datetime import datetime

from django.utils.timezone import now
from django.utils.translation import gettext_noop
from i18nfield.strings import LazyI18nString


def _enabled_key(item_id):
    return "sideburn_dgm_enabled_item_{}".format(item_id)


def _deadline_key(item_id):
    return "sideburn_dgm_leader_lock_item_{}".format(item_id)


def dgm_enabled(event, item_id) -> bool:
    return event.settings.get(_enabled_key(item_id), as_type=bool, default=False)


def dgm_enabled_items(event):
    """Return event products with Directed Group Management enabled."""
    return [item for item in event.items.all() if dgm_enabled(event, item.pk)]


def set_dgm_enabled(event, item_id, enabled: bool) -> None:
    if enabled:
        event.settings.set(_enabled_key(item_id), True)
    else:
        event.settings.delete(_enabled_key(item_id))


def dgm_leader_deadline(event, item_id) -> datetime | None:
    return event.settings.get(_deadline_key(item_id), as_type=datetime, default=None)


def set_dgm_leader_deadline(event, item_id, deadline: datetime | None) -> None:
    if deadline is not None:
        event.settings.set(_deadline_key(item_id), deadline.isoformat())
    else:
        event.settings.delete(_deadline_key(item_id))


def dgm_leader_editing_closed(event, item_id) -> bool:
    """
    True when leaders must not mutate slots for this product (DGM disabled or
    past the per-product leader deadline). Admins are unaffected.
    """
    if not dgm_enabled(event, item_id):
        return True
    deadline = dgm_leader_deadline(event, item_id)
    if deadline is None:
        return False
    return now() >= deadline


# --- Voucher email (per product) ---

def _mail_subject_key(item_id):
    return "sideburn_dgm_mail_subject_item_{}".format(item_id)


def _mail_text_key(item_id):
    return "sideburn_dgm_mail_text_item_{}".format(item_id)


DEFAULT_MAIL_SUBJECT = LazyI18nString.from_gettext(
    gettext_noop("Your directed ticket for {event}")
)

DEFAULT_MAIL_TEXT = LazyI18nString.from_gettext(
    gettext_noop(
        """Hello {name},

you have been invited to purchase a ticket for {event}
as part of the group {group}.

Product: {product}

You can redeem it in our ticket shop within the next {hours} hours
by entering the following voucher code:

{code}

Alternatively, you can just click on the following link:

{url}

Please note that this link is only valid within the next {hours} hours!

Best regards,
Your {event} team"""
    )
)


def _i18n_blank(value) -> bool:
    if value is None:
        return True
    if isinstance(value, LazyI18nString):
        return not any((v or "").strip() for v in value.data.values())
    return not str(value).strip()


def dgm_mail_subject(event, item_id) -> LazyI18nString:
    value = event.settings.get(
        _mail_subject_key(item_id), as_type=LazyI18nString, default=None
    )
    if _i18n_blank(value):
        return DEFAULT_MAIL_SUBJECT
    return value


def dgm_mail_text(event, item_id) -> LazyI18nString:
    value = event.settings.get(
        _mail_text_key(item_id), as_type=LazyI18nString, default=None
    )
    if _i18n_blank(value):
        return DEFAULT_MAIL_TEXT
    return value


def set_dgm_mail_subject(event, item_id, subject: LazyI18nString | None) -> None:
    if _i18n_blank(subject):
        event.settings.delete(_mail_subject_key(item_id))
    else:
        event.settings.set(_mail_subject_key(item_id), subject)


def set_dgm_mail_text(event, item_id, text: LazyI18nString | None) -> None:
    if _i18n_blank(text):
        event.settings.delete(_mail_text_key(item_id))
    else:
        event.settings.set(_mail_text_key(item_id), text)


def copy_dgm_mail_settings(src_event, src_item_id, dst_event, dst_item_id) -> None:
    """Copy customized voucher email templates only (not built-in defaults)."""
    subject = src_event.settings.get(
        _mail_subject_key(src_item_id), as_type=LazyI18nString, default=None
    )
    if not _i18n_blank(subject):
        set_dgm_mail_subject(dst_event, dst_item_id, subject)
    text = src_event.settings.get(
        _mail_text_key(src_item_id), as_type=LazyI18nString, default=None
    )
    if not _i18n_blank(text):
        set_dgm_mail_text(dst_event, dst_item_id, text)
