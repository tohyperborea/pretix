"""
Directed group assignment services (SID-231).

Run from the monorepo:
    cd src && pytest ../pretix-sideburn-core/tests/test_directed_group_services.py -v
"""
from datetime import timedelta
from unittest import mock

import pytest
from django.core import mail as djmail
from django.utils.timezone import now
from django_scopes import scopes_disabled
from i18nfield.strings import LazyI18nString

from pretix.base.models import (
    Event, Item, Order, OrderPosition, Organizer, Quota, User, Voucher,
    WaitingListEntry,
)
from pretix_sideburn_core.dgm import (
    set_dgm_enabled, set_dgm_leader_deadline, set_dgm_mail_subject, set_dgm_mail_text,
)
from pretix_sideburn_core.directed_group_services import (
    DirectedGroupServiceError, approve_slot, clear_slot, reject_slot, resend_voucher,
    retry_slot, submit_slot,
)
from pretix_sideburn_core.directed_group_status import get_slot_display_status
from pretix_sideburn_core.models import (
    CustomerAllowlistEntry, DirectedGroup, DirectedGroupCategory, DirectedGroupSlot,
)


@pytest.fixture
@scopes_disabled()
def env():
    organizer = Organizer.objects.create(name="Dummy", slug="dummy")
    organizer.settings.customer_accounts = True
    event = Event.objects.create(
        organizer=organizer,
        name="Dummy",
        slug="dummy",
        date_from=now(),
        live=True,
        plugins="pretix_sideburn_core",
    )
    event.settings.set("waiting_list_hours", 72)
    item = Item.objects.create(event=event, name="GA", default_price=100, admission=True)
    quota = Quota.objects.create(event=event, name="Q", size=10)
    quota.items.add(item)
    set_dgm_enabled(event, item.pk, True)
    leader = organizer.customers.create(
        email="leader@example.org", is_verified=True, is_active=True
    )
    assignee = organizer.customers.create(
        email="assignee@example.org", is_verified=True, is_active=True
    )
    category = DirectedGroupCategory.objects.create(event=event, name="Theme camps")
    group = DirectedGroup.objects.create(
        event=event,
        item=item,
        category=category,
        leader=leader,
        name="Camp Foo",
        slot_count=3,
    )
    admin = User.objects.create_user("admin@example.org", "admin")
    return {
        "organizer": organizer,
        "event": event,
        "item": item,
        "leader": leader,
        "assignee": assignee,
        "category": category,
        "group": group,
        "admin": admin,
    }


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_submit_allow_creates_voucher(mock_status, env):
    djmail.outbox = []
    slot = submit_slot(env["group"], "Alex", "assignee@example.org")

    assert slot.decision == ""
    assert slot.voucher_id is not None
    assert slot.voucher.tag == "directed-group"
    assert slot.voucher.item_id == env["item"].pk
    assert slot.voucher.block_quota is True
    assert get_slot_display_status(slot) == "voucher_sent"
    mock_status.assert_called_once_with(env["assignee"])
    assert len(djmail.outbox) == 1
    assert slot.voucher.code in djmail.outbox[0].body
    assert "Camp Foo" in djmail.outbox[0].body
    assert "Alex" in djmail.outbox[0].body


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_submit_uses_product_mail_templates(mock_status, env):
    set_dgm_mail_subject(
        env["event"], env["item"].pk, LazyI18nString({"en": "DGS invite {event}"})
    )
    set_dgm_mail_text(
        env["event"],
        env["item"].pk,
        LazyI18nString({"en": "Hi {name}, group {group}, code {code}"}),
    )
    djmail.outbox = []

    slot = submit_slot(env["group"], "Alex", "assignee@example.org")

    assert len(djmail.outbox) == 1
    assert "DGS invite" in djmail.outbox[0].subject
    assert "Hi Alex" in djmail.outbox[0].body
    assert "Camp Foo" in djmail.outbox[0].body
    assert slot.voucher.code in djmail.outbox[0].body


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_submit_unfamiliar_is_pending(mock_status, env):
    slot = submit_slot(env["group"], "Alex", "assignee@example.org")

    assert slot.decision == DirectedGroupSlot.DECISION_PENDING
    assert slot.voucher_id is None
    assert get_slot_display_status(slot) == "approval_pending"


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="deny",
)
def test_submit_deny_is_rejected(mock_status, env):
    slot = submit_slot(env["group"], "Alex", "assignee@example.org")

    assert slot.decision == DirectedGroupSlot.DECISION_REJECTED
    assert slot.voucher_id is None
    assert get_slot_display_status(slot) == "denied"


@pytest.mark.django_db
@scopes_disabled()
def test_submit_missing_customer_is_no_account(env):
    slot = submit_slot(env["group"], "Nobody", "missing@example.org")

    assert slot.decision == DirectedGroupSlot.DECISION_NO_ACCOUNT
    assert slot.customer_id is None
    assert slot.voucher_id is None
    assert get_slot_display_status(slot) == "no_account"


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_retry_after_account_exists(mock_status, env):
    slot = submit_slot(env["group"], "Later", "later@example.org")
    assert slot.decision == DirectedGroupSlot.DECISION_NO_ACCOUNT

    env["organizer"].customers.create(
        email="later@example.org", is_verified=True, is_active=True
    )
    slot = retry_slot(slot)

    assert slot.decision == ""
    assert slot.voucher_id is not None
    mock_status.assert_called_once()


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    side_effect=["unfamiliar", "allow"],
)
def test_approve_allowlists_and_creates_voucher(mock_status, env):
    slot = submit_slot(env["group"], "Alex", "assignee@example.org")
    assert slot.decision == DirectedGroupSlot.DECISION_PENDING

    slot = approve_slot(slot, user=env["admin"])

    assert slot.decision == ""
    assert slot.voucher_id is not None
    assert CustomerAllowlistEntry.objects.filter(
        organizer=env["organizer"], customer=env["assignee"]
    ).exists()


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_reject_pending(mock_status, env):
    slot = submit_slot(env["group"], "Alex", "assignee@example.org")
    slot = reject_slot(slot, user=env["admin"])

    assert slot.decision == DirectedGroupSlot.DECISION_REJECTED
    assert slot.decided_by_id == env["admin"].pk
    assert slot.voucher_id is None


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="deny",
)
def test_clear_denied(mock_status, env):
    denied = submit_slot(env["group"], "Deny", "assignee@example.org")
    assert get_slot_display_status(denied) == "denied"
    clear_slot(denied)
    assert not DirectedGroupSlot.objects.filter(pk=denied.pk).exists()


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_clear_approval_pending(mock_status, env):
    pending = submit_slot(env["group"], "Pat", "assignee@example.org")
    assert get_slot_display_status(pending) == "approval_pending"
    clear_slot(pending)
    assert not DirectedGroupSlot.objects.filter(pk=pending.pk).exists()


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_clear_blocked_for_voucher_sent(mock_status, env):
    sent = submit_slot(env["group"], "Alex", "assignee@example.org")
    assert get_slot_display_status(sent) == "voucher_sent"
    with pytest.raises(DirectedGroupServiceError) as exc:
        clear_slot(sent)
    assert exc.value.code == "invalid_state"


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_resend_expired_voucher(mock_status, env):
    slot = submit_slot(env["group"], "Alex", "assignee@example.org")
    old = slot.voucher
    old.valid_until = now() - timedelta(hours=1)
    old.save(update_fields=["valid_until"])
    assert get_slot_display_status(slot) == "voucher_expired"

    slot = resend_voucher(slot)
    assert slot.voucher_id != old.pk
    assert slot.voucher.is_active()
    old.refresh_from_db()
    assert old.is_expired()


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_already_ticketed_from_order_position(mock_status, env):
    order = Order.objects.create(
        event=env["event"],
        status=Order.STATUS_PAID,
        expires=now() + timedelta(days=1),
        total=100,
        customer=env["assignee"],
        sales_channel=env["organizer"].sales_channels.get(identifier="web"),
    )
    OrderPosition.objects.create(
        order=order,
        item=env["item"],
        price=100,
    )

    slot = submit_slot(env["group"], "Alex", "assignee@example.org")
    assert slot.decision == DirectedGroupSlot.DECISION_ALREADY_TICKETED
    assert slot.voucher_id is None
    mock_status.assert_not_called()


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_already_ticketed_from_other_group_slot(mock_status, env):
    other = DirectedGroup.objects.create(
        event=env["event"],
        item=env["item"],
        leader=env["leader"],
        name="Camp Bar",
        slot_count=2,
    )
    first = submit_slot(other, "Alex", "assignee@example.org")
    assert first.voucher_id is not None

    second = submit_slot(env["group"], "Alex", "assignee@example.org")
    assert second.decision == DirectedGroupSlot.DECISION_ALREADY_TICKETED
    assert second.voucher_id is None


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_already_ticketed_from_active_waitinglist_voucher(mock_status, env):
    voucher = Voucher.objects.create(
        event=env["event"],
        item=env["item"],
        max_usages=1,
        block_quota=True,
        valid_until=now() + timedelta(hours=72),
        tag="waiting-list",
    )
    WaitingListEntry.objects.create(
        event=env["event"],
        item=env["item"],
        email="assignee@example.org",
        voucher=voucher,
    )

    slot = submit_slot(env["group"], "Alex", "assignee@example.org")
    assert slot.decision == DirectedGroupSlot.DECISION_ALREADY_TICKETED
    assert slot.voucher_id is None
    mock_status.assert_not_called()


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_resend_marks_already_ticketed_instead_of_new_voucher(mock_status, env):
    slot = submit_slot(env["group"], "Alex", "assignee@example.org")
    old = slot.voucher
    old.valid_until = now() - timedelta(hours=1)
    old.save(update_fields=["valid_until"])

    order = Order.objects.create(
        event=env["event"],
        status=Order.STATUS_PAID,
        expires=now() + timedelta(days=1),
        total=100,
        customer=env["assignee"],
        sales_channel=env["organizer"].sales_channels.get(identifier="web"),
    )
    OrderPosition.objects.create(order=order, item=env["item"], price=100)

    slot = resend_voucher(slot)
    assert slot.decision == DirectedGroupSlot.DECISION_ALREADY_TICKETED
    assert slot.voucher_id == old.pk


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_approve_already_ticketed_skips_voucher(mock_status, env):
    slot = submit_slot(env["group"], "Alex", "assignee@example.org")
    order = Order.objects.create(
        event=env["event"],
        status=Order.STATUS_PAID,
        expires=now() + timedelta(days=1),
        total=100,
        customer=env["assignee"],
        sales_channel=env["organizer"].sales_channels.get(identifier="web"),
    )
    OrderPosition.objects.create(order=order, item=env["item"], price=100)

    slot = approve_slot(slot, user=env["admin"])
    assert slot.decision == DirectedGroupSlot.DECISION_ALREADY_TICKETED
    assert slot.voucher_id is None
    assert CustomerAllowlistEntry.objects.filter(customer=env["assignee"]).exists()


@pytest.mark.django_db
@scopes_disabled()
def test_leader_deadline_blocks_submit(env):
    set_dgm_leader_deadline(env["event"], env["item"].pk, now() - timedelta(hours=1))
    with pytest.raises(DirectedGroupServiceError) as exc:
        submit_slot(env["group"], "Alex", "assignee@example.org")
    assert exc.value.code == "leader_deadline"


@pytest.mark.django_db
@scopes_disabled()
def test_dgm_disabled_blocks_leader_submit(env):
    set_dgm_enabled(env["event"], env["item"].pk, False)
    with pytest.raises(DirectedGroupServiceError) as exc:
        submit_slot(env["group"], "Alex", "assignee@example.org")
    assert exc.value.code == "dgm_disabled"


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_capacity_and_duplicate_email(mock_status, env):
    env["group"].slot_count = 1
    env["group"].save(update_fields=["slot_count"])
    submit_slot(env["group"], "Alex", "assignee@example.org")

    with pytest.raises(DirectedGroupServiceError) as exc:
        submit_slot(env["group"], "Other", "other@example.org")
    assert exc.value.code == "capacity"

    env["group"].slot_count = 2
    env["group"].save(update_fields=["slot_count"])
    with pytest.raises(DirectedGroupServiceError) as exc:
        submit_slot(env["group"], "Alex Again", "assignee@example.org")
    assert exc.value.code == "duplicate_email"


@pytest.mark.django_db
@scopes_disabled()
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    side_effect=["unfamiliar", "allow"],
)
def test_admin_approve_ignores_leader_deadline(mock_status, env):
    slot = submit_slot(env["group"], "Alex", "assignee@example.org")
    set_dgm_leader_deadline(env["event"], env["item"].pk, now() - timedelta(hours=1))

    slot = approve_slot(slot, user=env["admin"])
    assert slot.voucher_id is not None
