"""
Directed Group Management admin UI (SID-232).

Run from the monorepo:
    cd src && pytest ../pretix-sideburn-core/tests/test_directed_groups_admin.py -v
"""
from unittest import mock

import pytest
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Event, Item, Organizer, Team, User
from pretix_sideburn_core.dgm import set_dgm_enabled
from pretix_sideburn_core.models import (
    DirectedGroup, DirectedGroupCategory, DirectedGroupSlot,
)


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
        date_from=now(),
        live=True,
        plugins="pretix_sideburn_core",
    )
    item = Item.objects.create(event=event, name="GA", default_price=100, admission=True)
    other_item = Item.objects.create(
        event=event, name="Other", default_price=50, admission=True
    )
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
    team = Team.objects.create(
        organizer=organizer,
        name="Admin",
        all_events=True,
        all_event_permissions=True,
        all_organizer_permissions=True,
    )
    team.members.add(admin)
    return {
        "organizer": organizer,
        "event": event,
        "item": item,
        "other_item": other_item,
        "leader": leader,
        "assignee": assignee,
        "category": category,
        "group": group,
        "admin": admin,
    }


def _url(name, event, **kwargs):
    return reverse(
        f"plugins:pretix_sideburn_core:{name}",
        kwargs={"organizer": event.organizer.slug, "event": event.slug, **kwargs},
    )


@pytest.mark.django_db
def test_list_orders_pending_first(client, env):
    with scopes_disabled():
        quiet = DirectedGroup.objects.create(
            event=env["event"],
            item=env["item"],
            name="Quiet Camp",
            slot_count=2,
        )
        pending_group = DirectedGroup.objects.create(
            event=env["event"],
            item=env["item"],
            name="Busy Camp",
            slot_count=5,
        )
        DirectedGroupSlot.objects.create(
            group=pending_group,
            name="A",
            email="a@example.org",
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
        DirectedGroupSlot.objects.create(
            group=pending_group,
            name="B",
            email="b@example.org",
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
        DirectedGroupSlot.objects.create(
            group=env["group"],
            name="C",
            email="c@example.org",
            decision=DirectedGroupSlot.DECISION_PENDING,
        )

    client.login(email="admin@example.org", password="admin")
    resp = client.get(_url("directed_groups", env["event"]))
    assert resp.status_code == 200
    content = resp.content.decode()
    # Category sections first (Theme camps), then uncategorized pending-first
    assert content.index("Camp Foo") < content.index("Busy Camp") < content.index(
        "Quiet Camp"
    )
    assert content.index("Theme camps") < content.index("Uncategorized")
    assert quiet.name in content


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_category_page_groups_and_slots(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Alex",
            email="assignee@example.org",
            customer=env["assignee"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )

    cat_url = _url("directed_groups.category", env["event"], pk=env["category"].pk)
    list_url = _url("directed_groups", env["event"])
    resp = client.get(list_url)
    assert cat_url in resp.content.decode()

    resp = client.get(cat_url)
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "Directed Groups" in content
    assert "Theme camps" in content
    assert "Camp Foo" in content
    assert "Alex" in content
    assert "Pending approval" in content

    slot = DirectedGroupSlot.objects.get(email="assignee@example.org")
    reject_url = _url(
        "directed_groups.slot_action",
        env["event"],
        pk=env["group"].pk,
        slot_pk=slot.pk,
        action="reject",
    )
    resp = client.post(reject_url, {"next": cat_url})
    assert resp.status_code == 302
    assert resp.url == cat_url
    with scopes_disabled():
        slot.refresh_from_db()
        assert slot.decision == DirectedGroupSlot.DECISION_REJECTED


@pytest.mark.django_db
def test_nav_and_permissions(client, env):
    client.login(email="admin@example.org", password="admin")
    list_url = _url("directed_groups", env["event"])
    resp = client.get(
        reverse(
            "control:event.index",
            kwargs={
                "organizer": env["organizer"].slug,
                "event": env["event"].slug,
            },
        )
    )
    assert resp.status_code == 200
    assert list_url in resp.content.decode()
    assert "Directed groups" in resp.content.decode()

    with scopes_disabled():
        no_denylist = User.objects.create_user("nodes@example.org", "dummy")
        Team.objects.create(
            organizer=env["organizer"],
            name="No denylist",
            all_events=True,
            all_event_permissions=True,
            all_organizer_permissions=False,
            limit_organizer_permissions={
                "organizer.customers:read": True,
                "organizer.customers:write": True,
            },
        ).members.add(no_denylist)

        no_customers = User.objects.create_user("nocust@example.org", "dummy")
        Team.objects.create(
            organizer=env["organizer"],
            name="Denylist only",
            all_events=True,
            all_event_permissions=True,
            all_organizer_permissions=False,
            limit_organizer_permissions={
                "organizer.sideburn_denylist:read": True,
                "organizer.sideburn_denylist:write": True,
            },
        ).members.add(no_customers)

        reader = User.objects.create_user("reader@example.org", "dummy")
        Team.objects.create(
            organizer=env["organizer"],
            name="Read only",
            all_events=True,
            all_event_permissions=True,
            all_organizer_permissions=False,
            limit_organizer_permissions={
                "organizer.customers:read": True,
                "organizer.sideburn_denylist:read": True,
            },
        ).members.add(reader)

    client.login(email="nodes@example.org", password="dummy")
    assert client.get(list_url).status_code == 403

    client.login(email="nocust@example.org", password="dummy")
    assert client.get(list_url).status_code == 403

    client.login(email="reader@example.org", password="dummy")
    assert client.get(list_url).status_code == 200
    assert client.get(_url("directed_groups.add", env["event"])).status_code == 403
    assert (
        client.post(
            _url("directed_groups.categories.add", env["event"]),
            {"name": "Nope"},
        ).status_code
        == 403
    )


@pytest.mark.django_db
def test_category_inline_crud(client, env):
    from pretix.base.models import LogEntry

    client.login(email="admin@example.org", password="admin")
    list_url = _url("directed_groups", env["event"])

    resp = client.post(
        _url("directed_groups.categories.add", env["event"]),
        {"name": "Villages"},
    )
    assert resp.status_code == 302
    assert resp.url == list_url
    with scopes_disabled():
        cat = env["event"].directed_group_categories.get(name="Villages")
        assert LogEntry.objects.filter(
            event=env["event"],
            action_type="pretix_sideburn_core.directed_group_category.added",
        ).exists()

    resp = client.post(
        _url("directed_groups.categories.edit", env["event"], pk=cat.pk),
        {"name": "Villages renamed"},
    )
    assert resp.status_code == 302
    with scopes_disabled():
        cat.refresh_from_db()
        assert cat.name == "Villages renamed"
        assert LogEntry.objects.filter(
            event=env["event"],
            action_type="pretix_sideburn_core.directed_group_category.changed",
        ).exists()

    resp = client.post(
        _url("directed_groups.categories.delete", env["event"], pk=cat.pk)
    )
    assert resp.status_code == 302
    with scopes_disabled():
        assert not env["event"].directed_group_categories.filter(pk=cat.pk).exists()
        env["group"].refresh_from_db()
        assert env["group"].category_id == env["category"].pk
        assert LogEntry.objects.filter(
            event=env["event"],
            action_type="pretix_sideburn_core.directed_group_category.deleted",
        ).exists()


@pytest.mark.django_db
def test_create_blocked_without_dgm_products(client, env):
    from pretix_sideburn_core.dgm import set_dgm_enabled

    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        set_dgm_enabled(env["event"], env["item"].pk, False)

    add_url = _url("directed_groups.add", env["event"])
    list_url = _url("directed_groups", env["event"])
    resp = client.get(add_url)
    assert resp.status_code == 302
    assert resp.url == list_url
    resp = client.get(list_url)
    assert b"Enable Directed Group Management" in resp.content


@pytest.mark.django_db
def test_group_crud_dgm_item_only(client, env):
    client.login(email="admin@example.org", password="admin")
    add_url = _url("directed_groups.add", env["event"])

    resp = client.get(add_url)
    assert resp.status_code == 200
    form = resp.context["form"]
    assert env["item"] in form.fields["item"].queryset
    assert env["other_item"] not in form.fields["item"].queryset

    resp = client.post(
        add_url,
        {
            "name": "New Camp",
            "item": env["other_item"].pk,
            "variation": "",
            "category": "",
            "leader": "",
            "slot_count": "2",
        },
    )
    assert resp.status_code == 200
    assert not DirectedGroup.objects.filter(name="New Camp").exists()

    resp = client.post(
        add_url,
        {
            "name": "New Camp",
            "item": env["item"].pk,
            "variation": "",
            "category": env["category"].pk,
            "leader": env["leader"].pk,
            "slot_count": "2",
        },
    )
    assert resp.status_code == 302
    with scopes_disabled():
        group = DirectedGroup.objects.get(name="New Camp")
        assert group.item_id == env["item"].pk
        assert group.slot_count == 2
        assert group.created_by_id == env["admin"].pk

    edit_url = _url("directed_groups.edit", env["event"], pk=group.pk)
    resp = client.post(
        edit_url,
        {
            "name": "New Camp Edited",
            "item": env["item"].pk,
            "variation": "",
            "category": env["category"].pk,
            "leader": env["leader"].pk,
            "slot_count": "4",
        },
    )
    assert resp.status_code == 302
    with scopes_disabled():
        group.refresh_from_db()
        assert group.name == "New Camp Edited"
        assert group.slot_count == 4

    with scopes_disabled():
        DirectedGroupSlot.objects.create(
            group=group,
            name="Occupied",
            email="occupied@example.org",
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
        DirectedGroupSlot.objects.create(
            group=group,
            name="Also",
            email="also@example.org",
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
    resp = client.post(
        edit_url,
        {
            "name": "New Camp Edited",
            "item": env["item"].pk,
            "variation": "",
            "category": env["category"].pk,
            "leader": env["leader"].pk,
            "slot_count": "1",
        },
    )
    assert resp.status_code == 200
    assert b"slots already assigned" in resp.content
    with scopes_disabled():
        group.refresh_from_db()
        assert group.slot_count == 4

    delete_url = _url("directed_groups.delete", env["event"], pk=group.pk)
    assert client.get(delete_url).status_code == 200
    assert client.post(delete_url).status_code == 302
    with scopes_disabled():
        assert not DirectedGroup.objects.filter(pk=group.pk).exists()


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_slot_submit_by_customer(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    detail_url = _url("directed_groups.detail", env["event"], pk=env["group"].pk)
    submit_url = _url(
        "directed_groups.submit_customer", env["event"], pk=env["group"].pk
    )
    resp = client.post(submit_url, {"customer": env["assignee"].pk})
    assert resp.status_code == 302
    assert resp.url == detail_url
    with scopes_disabled():
        slot = DirectedGroupSlot.objects.get(group=env["group"])
        assert slot.email == env["assignee"].email
        assert slot.customer_id == env["assignee"].pk
        assert slot.decision == DirectedGroupSlot.DECISION_PENDING


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_slot_submit_approve_reject(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    detail_url = _url("directed_groups.detail", env["event"], pk=env["group"].pk)
    submit_url = _url("directed_groups.submit", env["event"], pk=env["group"].pk)

    resp = client.post(
        submit_url,
        {"name": "Alex", "email": "assignee@example.org"},
    )
    assert resp.status_code == 302
    assert resp.url == detail_url
    with scopes_disabled():
        slot = DirectedGroupSlot.objects.get(group=env["group"])
        assert slot.decision == DirectedGroupSlot.DECISION_PENDING

    resp = client.get(detail_url)
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "Alex" in content
    assert "Pending approval" in content
    assert "Approve" in content
    assert "Add by account" in content
    assert "Add by email" in content
    assert 'id="dgm-slot-add-account-modal"' in content
    assert 'id="dgm-slot-add-email-modal"' in content

    approve_url = _url(
        "directed_groups.slot_action",
        env["event"],
        pk=env["group"].pk,
        slot_pk=slot.pk,
        action="approve",
    )
    with mock.patch(
        "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
        return_value="allow",
    ):
        # approve_slot allowlists then re-resolves; mock allow after approval path
        pass

    # Reject a second pending slot instead (approve path mutates familiarity via allowlist)
    with scopes_disabled():
        pending = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Pat",
            email="pat@example.org",
            customer=env["assignee"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )

    reject_url = _url(
        "directed_groups.slot_action",
        env["event"],
        pk=env["group"].pk,
        slot_pk=pending.pk,
        action="reject",
    )
    resp = client.post(reject_url)
    assert resp.status_code == 302
    with scopes_disabled():
        pending.refresh_from_db()
        assert pending.decision == DirectedGroupSlot.DECISION_REJECTED

    with mock.patch(
        "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
        return_value="allow",
    ):
        resp = client.post(approve_url)
    assert resp.status_code == 302
    with scopes_disabled():
        slot.refresh_from_db()
        assert slot.decision == ""
        assert slot.voucher_id is not None


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_slot_edit_clears_and_resubmits(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        slot = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Later",
            email="later@example.org",
            decision=DirectedGroupSlot.DECISION_NO_ACCOUNT,
        )
        env["organizer"].customers.create(
            email="edited@example.org", is_verified=True, is_active=True
        )

    edit_url = _url(
        "directed_groups.slot_action",
        env["event"],
        pk=env["group"].pk,
        slot_pk=slot.pk,
        action="edit",
    )
    resp = client.post(
        edit_url,
        {"name": "Edited", "email": "edited@example.org"},
    )
    assert resp.status_code == 302
    with scopes_disabled():
        assert not DirectedGroupSlot.objects.filter(pk=slot.pk).exists()
        new_slot = DirectedGroupSlot.objects.get(group=env["group"])
        assert new_slot.name == "Edited"
        assert new_slot.email == "edited@example.org"
        assert new_slot.voucher_id is not None


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_slot_retry_and_clear(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        slot = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Later",
            email="later@example.org",
            decision=DirectedGroupSlot.DECISION_NO_ACCOUNT,
        )

    retry_url = _url(
        "directed_groups.slot_action",
        env["event"],
        pk=env["group"].pk,
        slot_pk=slot.pk,
        action="retry",
    )
    # Still no account → stays no_account / error or no_account
    resp = client.post(retry_url)
    assert resp.status_code == 302

    with scopes_disabled():
        env["organizer"].customers.create(
            email="later@example.org", is_verified=True, is_active=True
        )
    resp = client.post(retry_url)
    assert resp.status_code == 302
    with scopes_disabled():
        slot.refresh_from_db()
        assert slot.voucher_id is not None
        assert slot.decision == ""

    with scopes_disabled():
        denied = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Denied",
            email="denied@example.org",
            decision=DirectedGroupSlot.DECISION_REJECTED,
        )
    clear_url = _url(
        "directed_groups.slot_action",
        env["event"],
        pk=env["group"].pk,
        slot_pk=denied.pk,
        action="clear",
    )
    resp = client.post(clear_url)
    assert resp.status_code == 302
    with scopes_disabled():
        assert not DirectedGroupSlot.objects.filter(pk=denied.pk).exists()


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_create_with_leader_slot(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    add_url = _url("directed_groups.add", env["event"])

    resp = client.get(add_url)
    assert resp.status_code == 200
    assert "Also send the leader a ticket" in resp.content.decode()

    resp = client.post(
        add_url,
        {
            "name": "Leader Camp",
            "item": env["item"].pk,
            "variation": "",
            "category": env["category"].pk,
            "leader": env["leader"].pk,
            "reserve_leader_slot": "on",
            "slot_count": "3",
        },
    )
    assert resp.status_code == 302
    with scopes_disabled():
        group = DirectedGroup.objects.get(name="Leader Camp")
        assert group.leader_id == env["leader"].pk
        slot = DirectedGroupSlot.objects.get(group=group)
        assert slot.email == env["leader"].email


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_create_leader_without_slot(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    add_url = _url("directed_groups.add", env["event"])
    resp = client.post(
        add_url,
        {
            "name": "No Slot Camp",
            "item": env["item"].pk,
            "variation": "",
            "category": "",
            "leader": env["leader"].pk,
            "slot_count": "2",
        },
    )
    assert resp.status_code == 302
    with scopes_disabled():
        group = DirectedGroup.objects.get(name="No Slot Camp")
        assert group.leader_id == env["leader"].pk
        assert not DirectedGroupSlot.objects.filter(group=group).exists()


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_list_add_leader_quick_action(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        group = DirectedGroup.objects.create(
            event=env["event"],
            item=env["item"],
            category=env["category"],
            name="Needs Leader",
            slot_count=2,
            leader=None,
        )

    list_url = _url("directed_groups", env["event"])
    resp = client.get(list_url)
    assert resp.status_code == 200
    content = resp.content.decode()
    assert 'data-dgm-set-leader' in content
    assert 'id="dgm-set-leader-modal"' in content
    assert 'id="dgm-set-leader-meta"' in content
    set_url = _url("directed_groups.set_leader", env["event"], pk=group.pk)
    assert set_url in content

    resp = client.post(
        set_url,
        {
            "leader": env["leader"].pk,
            "reserve_leader_slot": "on",
            "next": list_url,
        },
    )
    assert resp.status_code == 302
    assert resp.url == list_url
    with scopes_disabled():
        group.refresh_from_db()
        assert group.leader_id == env["leader"].pk
        slot = DirectedGroupSlot.objects.get(group=group)
        assert slot.email == env["leader"].email


@pytest.mark.django_db
def test_list_leader_ticketed_checkmark(client, env):
    from datetime import timedelta

    from django.utils.timezone import now
    from pretix.base.models import Order, OrderPosition

    client.login(email="admin@example.org", password="admin")
    list_url = _url("directed_groups", env["event"])

    resp = client.get(list_url)
    content = resp.content.decode()
    assert "fa-exclamation-circle" in content
    assert "Leader has no ticket" in content
    assert "fa-check-circle" not in content

    with scopes_disabled():
        order = Order.objects.create(
            event=env["event"],
            status=Order.STATUS_PENDING,
            expires=now() + timedelta(days=1),
            total=100,
            customer=env["leader"],
            sales_channel=env["organizer"].sales_channels.get(identifier="web"),
        )
        OrderPosition.objects.create(
            order=order,
            item=env["item"],
            price=100,
        )

    resp = client.get(list_url)
    content = resp.content.decode()
    assert "fa-exclamation-circle" in content
    assert "Leader has no ticket" in content
    assert "fa-check-circle" not in content

    with scopes_disabled():
        order.status = Order.STATUS_PAID
        order.save(update_fields=["status"])

    resp = client.get(list_url)
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "fa-check-circle" in content
    assert "Leader has a ticket" in content
    assert "Leader has no ticket" not in content


@pytest.mark.django_db
def test_list_slot_stats_ticketed_and_available(client, env):
    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        # 1 denied + 2 unused capacity → 0 ticketed / 3 total
        env["group"].slot_count = 3
        env["group"].save(update_fields=["slot_count"])
        DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Denied",
            email="denied@example.org",
            decision=DirectedGroupSlot.DECISION_REJECTED,
        )

    list_url = _url("directed_groups", env["event"])
    resp = client.get(list_url)
    assert resp.status_code == 200
    assert "0/3 ticketed" in resp.content.decode()


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_list_add_leader_full_group_requires_existing_slot(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        group = DirectedGroup.objects.create(
            event=env["event"],
            item=env["item"],
            category=env["category"],
            name="Full Camp",
            slot_count=1,
            leader=None,
        )
        DirectedGroupSlot.objects.create(
            group=group,
            name="Alex",
            email=env["assignee"].email,
            customer=env["assignee"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
        outsider = env["organizer"].customers.create(
            email="outsider@example.org", is_verified=True, is_active=True
        )

    list_url = _url("directed_groups", env["event"])
    set_url = _url("directed_groups.set_leader", env["event"], pk=group.pk)

    resp = client.post(
        set_url,
        {"leader": outsider.pk, "reserve_leader_slot": "on", "next": list_url},
    )
    assert resp.status_code == 302
    with scopes_disabled():
        group.refresh_from_db()
        assert group.leader_id is None
        assert DirectedGroupSlot.objects.filter(group=group).count() == 1

    resp = client.post(
        set_url,
        {"leader": env["assignee"].pk, "next": list_url},
    )
    assert resp.status_code == 302
    with scopes_disabled():
        group.refresh_from_db()
        assert group.leader_id == env["assignee"].pk
        assert DirectedGroupSlot.objects.filter(group=group).count() == 1


@pytest.mark.django_db
def test_approvals_empty_state(client, env):
    client.login(email="admin@example.org", password="admin")
    approvals_url = _url("directed_groups.approvals", env["event"])
    resp = client.get(approvals_url)
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "There are no assignments pending approval." in content
    assert "Approvals" in content
    assert _url("directed_groups", env["event"]) in content


@pytest.mark.django_db
def test_approvals_lists_pending_only(client, env):
    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        env["assignee"].name_parts = {"_scheme": "full", "full_name": "Assignee Person"}
        env["assignee"].save()
        pending = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Submitted Alex",
            email=env["assignee"].email,
            customer=env["assignee"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
        DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Rejected Pat",
            email="rejected@example.org",
            decision=DirectedGroupSlot.DECISION_REJECTED,
        )
        other_group = DirectedGroup.objects.create(
            event=env["event"],
            item=env["item"],
            name="Other Camp",
            slot_count=2,
        )
        DirectedGroupSlot.objects.create(
            group=other_group,
            name="No Account",
            email="nobody@example.org",
            decision=DirectedGroupSlot.DECISION_NO_ACCOUNT,
        )

    approvals_url = _url("directed_groups.approvals", env["event"])
    detail_url = _url("directed_groups.detail", env["event"], pk=env["group"].pk)
    resp = client.get(approvals_url)
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "Submitted Alex" in content
    assert "Assignee Person" in content
    assert env["assignee"].email in content
    assert "Camp Foo" in content
    assert "Theme camps" in content
    assert "GA" in content
    assert detail_url in content
    assert "Rejected Pat" not in content
    assert "No Account" not in content
    assert "Pending approval" not in content  # no status column
    assert str(pending.pk) in content
    assert "Approve selected" in content
    assert 'id="dgm-decision-modal"' in content

    list_resp = client.get(_url("directed_groups", env["event"]))
    list_content = list_resp.content.decode()
    assert approvals_url in list_content
    assert ">1<" in list_content or "badge\">1" in list_content


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_approvals_single_approve_redirects(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        slot = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Alex",
            email=env["assignee"].email,
            customer=env["assignee"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
    approvals_url = _url("directed_groups.approvals", env["event"])
    approve_url = _url(
        "directed_groups.slot_action",
        env["event"],
        pk=env["group"].pk,
        slot_pk=slot.pk,
        action="approve",
    )
    resp = client.post(approve_url, {"next": approvals_url})
    assert resp.status_code == 302
    assert resp.url == approvals_url
    with scopes_disabled():
        slot.refresh_from_db()
        assert slot.decision == ""
        assert slot.voucher_id is not None


@pytest.mark.django_db
def test_approvals_single_reject_redirects(client, env):
    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        slot = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Alex",
            email=env["assignee"].email,
            customer=env["assignee"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
    approvals_url = _url("directed_groups.approvals", env["event"])
    reject_url = _url(
        "directed_groups.slot_action",
        env["event"],
        pk=env["group"].pk,
        slot_pk=slot.pk,
        action="reject",
    )
    resp = client.post(reject_url, {"next": approvals_url})
    assert resp.status_code == 302
    assert resp.url == approvals_url
    with scopes_disabled():
        slot.refresh_from_db()
        assert slot.decision == DirectedGroupSlot.DECISION_REJECTED


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_approvals_bulk_approve_and_reject(mock_status, client, env):
    client.login(email="admin@example.org", password="admin")
    with scopes_disabled():
        other_event = Event.objects.create(
            organizer=env["organizer"],
            name="Other",
            slug="other",
            date_from=now(),
            live=True,
            plugins="pretix_sideburn_core",
        )
        other_item = Item.objects.create(
            event=other_event, name="Other GA", default_price=10, admission=True
        )
        other_group = DirectedGroup.objects.create(
            event=other_event,
            item=other_item,
            name="Foreign Camp",
            slot_count=2,
        )
        foreign_slot = DirectedGroupSlot.objects.create(
            group=other_group,
            name="Foreign",
            email="foreign@example.org",
            customer=env["assignee"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
        approve_me = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Approve Me",
            email=env["assignee"].email,
            customer=env["assignee"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
        reject_me = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Reject Me",
            email="rejectme@example.org",
            customer=env["leader"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
        already_rejected = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Already Rejected",
            email="already@example.org",
            decision=DirectedGroupSlot.DECISION_REJECTED,
        )

    approvals_url = _url("directed_groups.approvals", env["event"])
    bulk_url = _url("directed_groups.approvals.bulk", env["event"])

    resp = client.post(
        bulk_url,
        {
            "action": "approve",
            "slot_ids": [approve_me.pk, foreign_slot.pk, already_rejected.pk],
            "next": approvals_url,
        },
    )
    assert resp.status_code == 302
    assert resp.url == approvals_url
    with scopes_disabled():
        approve_me.refresh_from_db()
        foreign_slot.refresh_from_db()
        already_rejected.refresh_from_db()
        assert approve_me.decision == ""
        assert approve_me.voucher_id is not None
        assert foreign_slot.decision == DirectedGroupSlot.DECISION_PENDING
        assert already_rejected.decision == DirectedGroupSlot.DECISION_REJECTED

    resp = client.post(
        bulk_url,
        {
            "action": "reject",
            "slot_ids": [reject_me.pk, "not-an-id"],
            "next": approvals_url,
        },
    )
    assert resp.status_code == 302
    with scopes_disabled():
        reject_me.refresh_from_db()
        assert reject_me.decision == DirectedGroupSlot.DECISION_REJECTED


@pytest.mark.django_db
def test_approvals_permissions(client, env):
    with scopes_disabled():
        DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Alex",
            email=env["assignee"].email,
            customer=env["assignee"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
        reader = User.objects.create_user("approvals-reader@example.org", "dummy")
        Team.objects.create(
            organizer=env["organizer"],
            name="Approvals read",
            all_events=True,
            all_event_permissions=True,
            all_organizer_permissions=False,
            limit_organizer_permissions={
                "organizer.customers:read": True,
                "organizer.sideburn_denylist:read": True,
            },
        ).members.add(reader)

    approvals_url = _url("directed_groups.approvals", env["event"])
    bulk_url = _url("directed_groups.approvals.bulk", env["event"])

    client.login(email="approvals-reader@example.org", password="dummy")
    resp = client.get(approvals_url)
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "Alex" in content
    assert "Approve selected" not in content
    assert "data-dgm-decision" not in content

    resp = client.post(bulk_url, {"action": "reject", "slot_ids": [1]})
    assert resp.status_code == 403
