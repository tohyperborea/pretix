"""
Directed group ticket provenance swap (SID-234).

Run from the monorepo:
    cd src && pytest ../pretix-sideburn-core/tests/test_directed_group_provenance.py -v
"""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Event, Item, Order, OrderPosition, Organizer, Quota, Voucher
from pretix_sideburn_core.dgm import set_dgm_enabled
from pretix_sideburn_core.directed_group_services import (
    DirectedGroupServiceError, customer_has_swap_eligible_pair,
    find_ticketed_sibling_for_claim, swap_eligible_pairs_for_event,
    swap_slot_provenance,
)
from pretix_sideburn_core.directed_group_status import get_slot_display_status
from pretix_sideburn_core.models import (
    DirectedGroup, DirectedGroupCategory, DirectedGroupSlot,
)

ASSIGNEE_EMAIL = "assignee@example.org"
ASSIGNEE_PASSWORD = "assigneepass"
OTHER_EMAIL = "other@example.org"
OTHER_PASSWORD = "otherpass"


@pytest.fixture
@scopes_disabled()
def env():
    organizer = Organizer.objects.create(name="Dummy", slug="dummy")
    organizer.settings.customer_accounts = True
    organizer.settings.customer_accounts_native = True
    event = Event.objects.create(
        organizer=organizer,
        name="Dummy",
        slug="dummy",
        date_from=now() + timedelta(days=30),
        live=True,
        plugins="pretix_sideburn_core",
    )
    item = Item.objects.create(event=event, name="GA", default_price=100, admission=True)
    other_item = Item.objects.create(
        event=event, name="VIP", default_price=200, admission=True
    )
    quota = Quota.objects.create(event=event, name="Q", size=20)
    quota.items.add(item)
    quota.items.add(other_item)
    set_dgm_enabled(event, item.pk, True)
    set_dgm_enabled(event, other_item.pk, True)
    leader = organizer.customers.create(
        email="leader@example.org", is_verified=True, is_active=True
    )
    assignee = organizer.customers.create(
        email=ASSIGNEE_EMAIL, is_verified=True, is_active=True
    )
    assignee.set_password(ASSIGNEE_PASSWORD)
    assignee.save()
    other = organizer.customers.create(
        email=OTHER_EMAIL, is_verified=True, is_active=True
    )
    other.set_password(OTHER_PASSWORD)
    other.save()
    category = DirectedGroupCategory.objects.create(event=event, name="Theme camps")
    group_a = DirectedGroup.objects.create(
        event=event,
        item=item,
        category=category,
        leader=leader,
        name="Camp Foo",
        slot_count=3,
    )
    group_b = DirectedGroup.objects.create(
        event=event,
        item=item,
        category=category,
        leader=leader,
        name="Camp Bar",
        slot_count=3,
    )
    group_other_product = DirectedGroup.objects.create(
        event=event, item=other_item, leader=leader, name="VIP Camp", slot_count=2
    )
    return {
        "organizer": organizer,
        "event": event,
        "item": item,
        "other_item": other_item,
        "leader": leader,
        "assignee": assignee,
        "other": other,
        "category": category,
        "group_a": group_a,
        "group_b": group_b,
        "group_other_product": group_other_product,
    }


def _voucher(env, item=None, *, tag="Camp Foo"):
    return Voucher.objects.create(
        event=env["event"],
        item=item or env["item"],
        max_usages=1,
        redeemed=1,
        block_quota=True,
        tag=tag,
        comment="Directed group Camp Foo for assignee@example.org / Alex",
        valid_until=now() + timedelta(hours=72),
    )


def _paid_order_with_voucher(env, voucher, *, customer=None):
    customer = customer or env["assignee"]
    order = Order.objects.create(
        event=env["event"],
        status=Order.STATUS_PAID,
        expires=now() + timedelta(days=3),
        total=Decimal("100.00"),
        customer=customer,
        email=customer.email,
        sales_channel=env["organizer"].sales_channels.get(identifier="web"),
    )
    pos = OrderPosition.objects.create(
        order=order,
        item=voucher.item,
        voucher=voucher,
        price=Decimal("100.00"),
        attendee_email=customer.email,
    )
    return order, pos


def _ticket_purchased_slot(env, group, voucher=None, *, customer=None):
    customer = customer or env["assignee"]
    voucher = voucher or _voucher(env, group.item)
    _paid_order_with_voucher(env, voucher, customer=customer)
    return DirectedGroupSlot.objects.create(
        group=group,
        name="Alex",
        email=customer.email,
        customer=customer,
        voucher=voucher,
        decision="",
    )


def _already_ticketed_slot(env, group, *, customer=None):
    customer = customer or env["assignee"]
    return DirectedGroupSlot.objects.create(
        group=group,
        name="Alex",
        email=customer.email,
        customer=customer,
        decision=DirectedGroupSlot.DECISION_ALREADY_TICKETED,
    )


def _voucher_sent_slot(env, group, *, customer=None):
    customer = customer or env["assignee"]
    voucher = Voucher.objects.create(
        event=env["event"],
        item=group.item,
        max_usages=1,
        redeemed=0,
        block_quota=True,
        tag="directed-group",
        valid_until=now() + timedelta(hours=72),
    )
    return DirectedGroupSlot.objects.create(
        group=group,
        name="Alex",
        email=customer.email,
        customer=customer,
        voucher=voucher,
        decision="",
    )


def _login_assignee(client, env):
    resp = client.post(
        "/{}/account/login".format(env["organizer"].slug),
        {"email": ASSIGNEE_EMAIL, "password": ASSIGNEE_PASSWORD},
    )
    assert resp.status_code == 302


def _login_other(client, env):
    resp = client.post(
        "/{}/account/login".format(env["organizer"].slug),
        {"email": OTHER_EMAIL, "password": OTHER_PASSWORD},
    )
    assert resp.status_code == 302


def _assignee_url(env):
    return "/{}/{}/directed-groups/my-assignments/".format(
        env["organizer"].slug, env["event"].slug
    )


def _claim_url(env, slot):
    return "/{}/{}/directed-groups/my-assignments/slots/{}/claim/".format(
        env["organizer"].slug, env["event"].slug, slot.pk
    )


def _event_index(env):
    return "/{}/{}/".format(env["organizer"].slug, env["event"].slug)


@pytest.mark.django_db
@scopes_disabled()
def test_swap_moves_voucher_and_flips_statuses(env):
    voucher = _voucher(env, tag="Theme camps | Camp Foo")
    purchased = _ticket_purchased_slot(env, env["group_a"], voucher)
    already_ticketed = _already_ticketed_slot(env, env["group_b"])
    voucher_id = purchased.voucher_id
    order_pks = list(
        OrderPosition.objects.filter(voucher_id=voucher_id).values_list("pk", flat=True)
    )

    demoted, claimed = swap_slot_provenance(
        purchased, already_ticketed, customer=env["assignee"]
    )

    demoted.refresh_from_db()
    claimed.refresh_from_db()
    voucher.refresh_from_db()
    assert demoted.pk == purchased.pk
    assert claimed.pk == already_ticketed.pk
    assert demoted.voucher_id is None
    assert demoted.decision == DirectedGroupSlot.DECISION_ALREADY_TICKETED
    assert get_slot_display_status(demoted) == "already_ticketed"
    assert claimed.voucher_id == voucher_id
    assert claimed.decision == ""
    assert get_slot_display_status(claimed) == "ticket_purchased"
    assert demoted.decided_by_id is None
    assert claimed.decided_by_id is None
    assert voucher.tag == "Theme camps | Camp Bar"
    assert "Camp Bar" in voucher.comment
    assert list(
        OrderPosition.objects.filter(voucher_id=voucher_id).values_list("pk", flat=True)
    ) == order_pks


@pytest.mark.django_db
@scopes_disabled()
def test_swap_rejects_voucher_sent_source(env):
    sent = _voucher_sent_slot(env, env["group_a"])
    already = _already_ticketed_slot(env, env["group_b"])
    with pytest.raises(DirectedGroupServiceError) as exc:
        swap_slot_provenance(sent, already, customer=env["assignee"])
    assert exc.value.code == "invalid_state"


@pytest.mark.django_db
@scopes_disabled()
def test_swap_rejects_ticket_canceled(env):
    ticketed = _ticket_purchased_slot(env, env["group_a"])
    already = _already_ticketed_slot(env, env["group_b"])
    pos = OrderPosition.objects.get(voucher=ticketed.voucher)
    pos.canceled = True
    pos.save(update_fields=["canceled"])
    ticketed.voucher.redeemed = 0
    ticketed.voucher.save(update_fields=["redeemed"])
    assert get_slot_display_status(ticketed) == "ticket_canceled"

    with pytest.raises(DirectedGroupServiceError) as exc:
        swap_slot_provenance(ticketed, already, customer=env["assignee"])
    assert exc.value.code == "invalid_state"


@pytest.mark.django_db
@scopes_disabled()
def test_swap_rejects_wrong_customer(env):
    ticketed = _ticket_purchased_slot(env, env["group_a"])
    already = _already_ticketed_slot(env, env["group_b"])
    with pytest.raises(DirectedGroupServiceError) as exc:
        swap_slot_provenance(ticketed, already, customer=env["other"])
    assert exc.value.code == "not_owner"


@pytest.mark.django_db
@scopes_disabled()
def test_swap_rejects_product_mismatch(env):
    ticketed = _ticket_purchased_slot(env, env["group_a"])
    already = _already_ticketed_slot(env, env["group_other_product"])
    with pytest.raises(DirectedGroupServiceError) as exc:
        swap_slot_provenance(ticketed, already, customer=env["assignee"])
    assert exc.value.code == "product_mismatch"


@pytest.mark.django_db
@scopes_disabled()
def test_swap_rejects_wrong_already_status(env):
    ticketed = _ticket_purchased_slot(env, env["group_a"])
    pending = DirectedGroupSlot.objects.create(
        group=env["group_b"],
        name="Alex",
        email=env["assignee"].email,
        customer=env["assignee"],
        decision=DirectedGroupSlot.DECISION_PENDING,
    )
    with pytest.raises(DirectedGroupServiceError) as exc:
        swap_slot_provenance(ticketed, pending, customer=env["assignee"])
    assert exc.value.code == "invalid_state"


@pytest.mark.django_db
@scopes_disabled()
def test_find_ticketed_sibling_and_eligible_pairs(env):
    ticketed = _ticket_purchased_slot(env, env["group_a"])
    already = _already_ticketed_slot(env, env["group_b"])
    assert find_ticketed_sibling_for_claim(already, env["assignee"]).pk == ticketed.pk
    pairs = swap_eligible_pairs_for_event(env["event"], env["assignee"])
    assert len(pairs) == 1
    assert pairs[0]["ticketed"].pk == ticketed.pk
    assert [s.pk for s in pairs[0]["already"]] == [already.pk]
    assert customer_has_swap_eligible_pair(env["event"], env["assignee"])


@pytest.mark.django_db
@scopes_disabled()
def test_no_eligible_pair_without_already_ticketed(env):
    _ticket_purchased_slot(env, env["group_a"])
    assert not customer_has_swap_eligible_pair(env["event"], env["assignee"])


@pytest.mark.django_db
def test_cta_only_when_swap_eligible(client, env):
    _login_assignee(client, env)
    resp = client.get(_event_index(env))
    assert resp.status_code == 200
    assert b"Choose ticket source" not in resp.content

    with scopes_disabled():
        _ticket_purchased_slot(env, env["group_a"])
        _already_ticketed_slot(env, env["group_b"])

    resp = client.get(_event_index(env))
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "Choose ticket source" in content
    assert _assignee_url(env) in content


@pytest.mark.django_db
def test_assignee_page_requires_login(client, env):
    with scopes_disabled():
        _ticket_purchased_slot(env, env["group_a"])
    resp = client.get(_assignee_url(env))
    assert resp.status_code == 302
    assert "account/login" in resp.url


@pytest.mark.django_db
def test_assignee_page_renders_with_event_context(client, env):
    """TemplateView URL kwargs must not shadow request.event (NoReverseMatch)."""
    with scopes_disabled():
        _ticket_purchased_slot(env, env["group_a"])
        _already_ticketed_slot(env, env["group_b"])

    _login_assignee(client, env)
    resp = client.get(_assignee_url(env))
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "Theme camps" in content
    assert "Camp Foo" in content
    assert "Camp Bar" in content
    assert "Use this group as my ticket source" in content


@pytest.mark.django_db
def test_assignee_page_404_without_slots(client, env):
    _login_assignee(client, env)
    assert client.get(_assignee_url(env)).status_code == 404


@pytest.mark.django_db
def test_claim_post_swaps_and_redirects(client, env):
    with scopes_disabled():
        ticketed = _ticket_purchased_slot(env, env["group_a"])
        already = _already_ticketed_slot(env, env["group_b"])
        voucher_id = ticketed.voucher_id

    _login_assignee(client, env)
    resp = client.post(_claim_url(env, already))
    assert resp.status_code == 302
    assert resp.url == _assignee_url(env)

    with scopes_disabled():
        ticketed.refresh_from_db()
        already.refresh_from_db()
        assert ticketed.voucher_id is None
        assert already.voucher_id == voucher_id
        assert get_slot_display_status(ticketed) == "already_ticketed"
        assert get_slot_display_status(already) == "ticket_purchased"


@pytest.mark.django_db
def test_claim_rejects_other_customer(client, env):
    with scopes_disabled():
        _ticket_purchased_slot(env, env["group_a"])
        already = _already_ticketed_slot(env, env["group_b"])

    _login_other(client, env)
    resp = client.post(_claim_url(env, already))
    assert resp.status_code == 302

    with scopes_disabled():
        already.refresh_from_db()
        assert already.decision == DirectedGroupSlot.DECISION_ALREADY_TICKETED
        assert already.voucher_id is None
