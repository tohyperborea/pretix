"""
Directed Group Management leader UI (SID-233).

Run from the monorepo:
    cd src && pytest ../pretix-sideburn-core/tests/test_directed_groups_leader.py -v
"""
from datetime import timedelta
from unittest import mock

import pytest
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Event, Item, Organizer, Quota
from pretix_sideburn_core.dgm import set_dgm_enabled, set_dgm_leader_deadline
from pretix_sideburn_core.directed_group_services import submit_slot
from pretix_sideburn_core.models import DirectedGroup, DirectedGroupSlot

LEADER_EMAIL = "leader@example.org"
LEADER_PASSWORD = "leaderpass"
ASSIGNEE_EMAIL = "assignee@example.org"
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
    quota = Quota.objects.create(event=event, name="Q", size=10)
    quota.items.add(item)
    set_dgm_enabled(event, item.pk, True)
    leader = organizer.customers.create(
        email=LEADER_EMAIL, is_verified=True, is_active=True
    )
    leader.set_password(LEADER_PASSWORD)
    leader.save()
    assignee = organizer.customers.create(
        email=ASSIGNEE_EMAIL, is_verified=True, is_active=True
    )
    other = organizer.customers.create(
        email=OTHER_EMAIL, is_verified=True, is_active=True
    )
    other.set_password(OTHER_PASSWORD)
    other.save()
    group = DirectedGroup.objects.create(
        event=event,
        item=item,
        leader=leader,
        name="Camp Foo",
        slot_count=3,
    )
    return {
        "organizer": organizer,
        "event": event,
        "item": item,
        "leader": leader,
        "assignee": assignee,
        "other": other,
        "group": group,
    }


def _login_leader(client, env):
    resp = client.post(
        "/{}/account/login".format(env["organizer"].slug),
        {"email": LEADER_EMAIL, "password": LEADER_PASSWORD},
    )
    assert resp.status_code == 302


def _login_other(client, env):
    resp = client.post(
        "/{}/account/login".format(env["organizer"].slug),
        {"email": OTHER_EMAIL, "password": OTHER_PASSWORD},
    )
    assert resp.status_code == 302


def _leader_url(env):
    return "/{}/{}/directed-groups/".format(
        env["organizer"].slug, env["event"].slug
    )


def _slot_url(env, group, slot, action):
    return (
        "/{}/{}/directed-groups/{}/slots/{}/{}/".format(
            env["organizer"].slug,
            env["event"].slug,
            group.pk,
            slot.pk,
            action,
        )
    )


def _event_index(env):
    return "/{}/{}/".format(env["organizer"].slug, env["event"].slug)


@pytest.mark.django_db
def test_cta_only_for_logged_in_leader(client, env):
    # Sideburn requires login for the event shop; CTA is only for leaders.
    resp = client.get(_event_index(env))
    assert resp.status_code == 302
    assert "account/login" in resp.url

    _login_other(client, env)
    resp = client.get(_event_index(env))
    assert resp.status_code == 200
    assert b"Manage directed groups" not in resp.content

    client.logout()
    _login_leader(client, env)
    resp = client.get(_event_index(env))
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "Manage directed groups" in content
    assert _leader_url(env) in content


@pytest.mark.django_db
def test_leader_page_404_for_non_leader(client, env):
    _login_other(client, env)
    assert client.get(_leader_url(env)).status_code == 404


@pytest.mark.django_db
def test_leader_page_requires_login(client, env):
    resp = client.get(_leader_url(env))
    assert resp.status_code == 302
    assert "account/login" in resp.url


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_submit_retry_clear(mock_status, client, env):
    _login_leader(client, env)
    url = _leader_url(env)
    resp = client.get(url)
    assert resp.status_code == 200
    assert "Camp Foo" in resp.content.decode()

    resp = client.post(
        url,
        {
            "group": env["group"].pk,
            f"g{env['group'].pk}-name": "Alex",
            f"g{env['group'].pk}-email": ASSIGNEE_EMAIL,
        },
    )
    assert resp.status_code == 302
    with scopes_disabled():
        slot = DirectedGroupSlot.objects.get(group=env["group"])
        assert slot.email == ASSIGNEE_EMAIL
        assert slot.decision == DirectedGroupSlot.DECISION_PENDING

    clear_url = _slot_url(env, env["group"], slot, "clear")
    resp = client.post(clear_url)
    assert resp.status_code == 302
    with scopes_disabled():
        assert not DirectedGroupSlot.objects.filter(pk=slot.pk).exists()

    resp = client.post(
        url,
        {
            "group": env["group"].pk,
            f"g{env['group'].pk}-name": "Later",
            f"g{env['group'].pk}-email": "later@example.org",
        },
    )
    assert resp.status_code == 302
    with scopes_disabled():
        slot = DirectedGroupSlot.objects.get(group=env["group"])
        assert slot.decision == DirectedGroupSlot.DECISION_NO_ACCOUNT

    retry_url = _slot_url(env, env["group"], slot, "retry")
    resp = client.post(retry_url)
    assert resp.status_code == 302
    with scopes_disabled():
        slot.refresh_from_db()
        assert slot.decision == DirectedGroupSlot.DECISION_NO_ACCOUNT

    with scopes_disabled():
        env["organizer"].customers.create(
            email="later@example.org", is_verified=True, is_active=True
        )
    resp = client.post(retry_url)
    assert resp.status_code == 302
    with scopes_disabled():
        slot.refresh_from_db()
        assert slot.decision == DirectedGroupSlot.DECISION_PENDING


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="allow",
)
def test_resend_expired_voucher(mock_status, client, env):
    _login_leader(client, env)
    with scopes_disabled():
        slot = submit_slot(
            env["group"], "Alex", ASSIGNEE_EMAIL, as_leader=True
        )
        voucher = slot.voucher
        old_pk = voucher.pk
        voucher.valid_until = now() - timedelta(hours=1)
        voucher.save(update_fields=["valid_until"])

    resp = client.post(_slot_url(env, env["group"], slot, "resend"))
    assert resp.status_code == 302
    with scopes_disabled():
        slot.refresh_from_db()
        assert slot.voucher_id is not None
        assert slot.voucher_id != old_pk


@pytest.mark.django_db
def test_cannot_mutate_other_leaders_group(client, env):
    with scopes_disabled():
        other_group = DirectedGroup.objects.create(
            event=env["event"],
            item=env["item"],
            leader=env["other"],
            name="Other Camp",
            slot_count=2,
        )
        slot = DirectedGroupSlot.objects.create(
            group=other_group,
            name="X",
            email="x@example.org",
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
    _login_leader(client, env)
    resp = client.post(_slot_url(env, other_group, slot, "clear"))
    assert resp.status_code == 404
    with scopes_disabled():
        assert DirectedGroupSlot.objects.filter(pk=slot.pk).exists()


@pytest.mark.django_db
@mock.patch(
    "pretix_sideburn_core.directed_group_services.get_customer_familiarity_status",
    return_value="unfamiliar",
)
def test_deadline_blocks_mutations(mock_status, client, env):
    set_dgm_leader_deadline(env["event"], env["item"].pk, now() - timedelta(hours=1))
    _login_leader(client, env)
    url = _leader_url(env)
    resp = client.get(url)
    assert resp.status_code == 200
    content = resp.content.decode()
    assert "deadline" in content.lower()
    assert "slots remaining" not in content

    resp = client.post(
        url,
        {
            "group": env["group"].pk,
            f"g{env['group'].pk}-name": "Alex",
            f"g{env['group'].pk}-email": ASSIGNEE_EMAIL,
        },
    )
    assert resp.status_code == 302
    with scopes_disabled():
        assert not DirectedGroupSlot.objects.filter(group=env["group"]).exists()


@pytest.mark.django_db
def test_leader_can_clear_approval_pending(client, env):
    with scopes_disabled():
        slot = DirectedGroupSlot.objects.create(
            group=env["group"],
            name="Alex",
            email=ASSIGNEE_EMAIL,
            customer=env["assignee"],
            decision=DirectedGroupSlot.DECISION_PENDING,
        )
    _login_leader(client, env)
    resp = client.post(_slot_url(env, env["group"], slot, "clear"))
    assert resp.status_code == 302
    with scopes_disabled():
        assert not DirectedGroupSlot.objects.filter(pk=slot.pk).exists()
