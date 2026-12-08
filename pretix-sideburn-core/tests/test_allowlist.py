"""
Organizer customer allowlist: list, search, manual add/remove, uniqueness.

Run from the monorepo:
    cd src && pytest ../pretix-sideburn-core/tests/test_allowlist.py -v
"""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import IntegrityError
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Event, Item, Order, OrderPosition, Organizer, Team, User
from pretix_sideburn_core.models import CustomerAllowlistEntry


@pytest.fixture
@scopes_disabled()
def env():
    organizer = Organizer.objects.create(name="Dummy", slug="dummy")
    organizer.settings.customer_accounts = True
    organizer.settings.customer_accounts_native = True
    Event.objects.create(
        organizer=organizer,
        name="Dummy",
        slug="dummy",
        date_from=now(),
        live=True,
        plugins="pretix_sideburn_core",
    )
    customer = organizer.customers.create(
        email="john@example.org", is_verified=True, is_active=True
    )
    other = organizer.customers.create(
        email="jane@example.org", is_verified=True, is_active=True
    )
    user = User.objects.create_user("dummy@dummy.dummy", "dummy")
    team = Team.objects.create(
        organizer=organizer, all_organizer_permissions=True, name="Admin team"
    )
    team.members.add(user)
    return {
        "organizer": organizer,
        "customer": customer,
        "other": other,
        "user": user,
    }


@pytest.mark.django_db
@scopes_disabled()
def test_allowlist_entry_unique_per_organizer(env):
    CustomerAllowlistEntry.objects.create(
        organizer=env["organizer"], customer=env["customer"]
    )
    with pytest.raises(IntegrityError):
        CustomerAllowlistEntry.objects.create(
            organizer=env["organizer"], customer=env["customer"]
        )


@pytest.mark.django_db
def test_allowlist_list_and_search(client, env):
    with scopes_disabled():
        CustomerAllowlistEntry.objects.create(
            organizer=env["organizer"],
            customer=env["customer"],
            created_by=env["user"],
        )
        CustomerAllowlistEntry.objects.create(
            organizer=env["organizer"],
            customer=env["other"],
        )

    client.login(email="dummy@dummy.dummy", password="dummy")
    resp = client.get("/control/organizer/dummy/sideburn-core/allowlist/")
    assert resp.status_code == 200
    content = resp.content.decode()
    assert env["customer"].identifier in content
    assert env["other"].identifier in content
    assert "Allowlist" in content
    assert "Manual" in content
    assert "Automatic" in content
    assert "fa-trash" in content
    assert "/sideburn-core/allowlist/" in content
    assert "/sideburn-core/denylist/" in content

    resp = client.get(
        "/control/organizer/dummy/sideburn-core/allowlist/",
        {"query": "john@example.org"},
    )
    content = resp.content.decode()
    assert env["customer"].identifier in content
    assert env["other"].identifier not in content


@pytest.mark.django_db
def test_allowlist_manual_add(client, env):
    client.login(email="dummy@dummy.dummy", password="dummy")

    resp = client.get("/control/organizer/dummy/sideburn-core/allowlist/add/")
    assert resp.status_code == 200

    resp = client.post(
        "/control/organizer/dummy/sideburn-core/allowlist/add/",
        {"customer": env["customer"].pk},
    )
    assert resp.status_code == 302
    with scopes_disabled():
        entry = CustomerAllowlistEntry.objects.get(
            organizer=env["organizer"], customer=env["customer"]
        )
        assert entry.created_by_id == env["user"].pk

    resp = client.post(
        "/control/organizer/dummy/sideburn-core/allowlist/add/",
        {"customer": env["customer"].pk},
    )
    assert resp.status_code == 200
    with scopes_disabled():
        assert (
            CustomerAllowlistEntry.objects.filter(
                organizer=env["organizer"], customer=env["customer"]
            ).count()
            == 1
        )


@pytest.mark.django_db
def test_allowlist_remove(client, env):
    with scopes_disabled():
        entry = CustomerAllowlistEntry.objects.create(
            organizer=env["organizer"],
            customer=env["customer"],
            created_by=env["user"],
        )

    client.login(email="dummy@dummy.dummy", password="dummy")
    resp = client.get(
        "/control/organizer/dummy/sideburn-core/allowlist/{}/delete/".format(entry.pk)
    )
    assert resp.status_code == 200
    resp = client.post(
        "/control/organizer/dummy/sideburn-core/allowlist/{}/delete/".format(entry.pk)
    )
    assert resp.status_code == 302
    with scopes_disabled():
        assert not CustomerAllowlistEntry.objects.filter(pk=entry.pk).exists()


@pytest.mark.django_db
def test_allowlist_customer_select2_shows_name_and_email(client, env):
    with scopes_disabled():
        env["customer"].name_parts = {"_scheme": "full", "full_name": "John Doe"}
        env["customer"].name_cached = "John Doe"
        env["customer"].save()

    client.login(email="dummy@dummy.dummy", password="dummy")
    resp = client.get(
        "/control/organizer/dummy/sideburn-core/allowlist/customers/select2/",
        {"query": "john"},
    )
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert any(
        r["id"] == env["customer"].pk and r["text"] == "John Doe (john@example.org)"
        for r in results
    )


@pytest.mark.django_db
def test_allowlist_requires_customer_permission(client, env):
    with scopes_disabled():
        limited = User.objects.create_user("limited@dummy.dummy", "dummy")
        Team.objects.create(
            organizer=env["organizer"],
            name="No customers",
            all_organizer_permissions=False,
            limit_organizer_permissions={"organizer.settings.general:write": True},
        ).members.add(limited)

    client.login(email="limited@dummy.dummy", password="dummy")
    resp = client.get("/control/organizer/dummy/sideburn-core/allowlist/")
    assert resp.status_code == 403


@pytest.mark.django_db
def test_allowlist_hides_denylist_tab_without_denylist_permission(client, env):
    with scopes_disabled():
        customers_only = User.objects.create_user("customers@dummy.dummy", "dummy")
        Team.objects.create(
            organizer=env["organizer"],
            name="Customers only",
            all_organizer_permissions=False,
            limit_organizer_permissions={
                "organizer.customers:read": True,
                "organizer.customers:write": True,
            },
        ).members.add(customers_only)

    client.login(email="customers@dummy.dummy", password="dummy")
    resp = client.get("/control/organizer/dummy/sideburn-core/allowlist/")
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "/sideburn-core/allowlist/" in content
    assert "/sideburn-core/denylist/" not in content


@pytest.mark.django_db
def test_allowlist_denylist_permission_alone_is_not_enough(client, env):
    with scopes_disabled():
        denylist_user = User.objects.create_user("denylist@dummy.dummy", "dummy")
        Team.objects.create(
            organizer=env["organizer"],
            name="Denylist only",
            all_organizer_permissions=False,
            limit_organizer_permissions={
                "organizer.sideburn_denylist:read": True,
                "organizer.sideburn_denylist:write": True,
            },
        ).members.add(denylist_user)

    client.login(email="denylist@dummy.dummy", password="dummy")
    resp = client.get("/control/organizer/dummy/sideburn-core/allowlist/")
    assert resp.status_code == 403
    resp = client.get(
        "/control/organizer/dummy/sideburn-core/allowlist/customers/select2/",
        {"query": "john"},
    )
    assert resp.status_code == 403


@pytest.mark.django_db
def test_allowlist_list_shows_sync_button(client, env):
    client.login(email="dummy@dummy.dummy", password="dummy")
    resp = client.get("/control/organizer/dummy/sideburn-core/allowlist/")
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "/sideburn-core/allowlist/sync/" in content
    assert "Sync from past attendance" in content


@pytest.mark.django_db
def test_allowlist_manual_sync(client, env):
    with scopes_disabled():
        past = now() - timedelta(days=7)
        event = Event.objects.get(slug="dummy")
        event.date_from = past - timedelta(days=3)
        event.date_to = past
        event.save()
        admission = Item.objects.create(
            event=event, name="Admission", default_price=100, admission=True, active=True
        )
        channel = env["organizer"].sales_channels.get(identifier="web")
        order = Order.objects.create(
            event=event,
            customer=env["customer"],
            email=env["customer"].email,
            status=Order.STATUS_PAID,
            total=Decimal("100.00"),
            datetime=now(),
            expires=now() + timedelta(days=10),
            sales_channel=channel,
        )
        OrderPosition.objects.create(
            order=order, item=admission, price=Decimal("100.00")
        )
        assert CustomerAllowlistEntry.objects.count() == 0

    client.login(email="dummy@dummy.dummy", password="dummy")
    resp = client.post("/control/organizer/dummy/sideburn-core/allowlist/sync/")
    assert resp.status_code == 302
    assert resp["Location"].endswith("/sideburn-core/allowlist/")
    with scopes_disabled():
        assert CustomerAllowlistEntry.objects.filter(customer=env["customer"]).count() == 1


@pytest.mark.django_db
def test_allowlist_sync_requires_write_permission(client, env):
    with scopes_disabled():
        read_only = User.objects.create_user("readonly@dummy.dummy", "dummy")
        Team.objects.create(
            organizer=env["organizer"],
            name="Read only",
            all_organizer_permissions=False,
            limit_organizer_permissions={"organizer.customers:read": True},
        ).members.add(read_only)

    client.login(email="readonly@dummy.dummy", password="dummy")
    resp = client.get("/control/organizer/dummy/sideburn-core/allowlist/")
    assert resp.status_code == 200
    assert "/sideburn-core/allowlist/sync/" not in resp.content.decode()
    resp = client.post("/control/organizer/dummy/sideburn-core/allowlist/sync/")
    assert resp.status_code == 403
