from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils.timezone import now
from django_scopes import scopes_disabled

from pretix.base.models import Organizer
from pretix.base.models.items import SubEventItem
from pretix.base.services.orders import OrderError, _perform_order
from pretix.base.signals import CustomerPriceOffer, get_customer_pricing
from pretix.presale.productlist import prepare_item_list_for_shop


@pytest.fixture
def shop(db, client):
    with scopes_disabled():
        organizer = Organizer.objects.create(
            name='SideBurn', slug='sideburn', plugins='pretix.plugins.banktransfer',
        )
        organizer.settings.customer_accounts = True
        organizer.settings.customer_accounts_native = True
        event = organizer.events.create(
            name='Burn', slug='burn', date_from=now() + timedelta(days=1), live=True,
            plugins='pretix_sideburn_core,pretix.plugins.banktransfer',
        )
        event.settings.set('payment_banktransfer__enabled', True)
        event.settings.set('attendee_names_asked', False)
        event.settings.set('invoice_address_asked', False)
        item = event.items.create(name='Regular Ticket', default_price=100, original_price=125, admission=True)
        quota = event.quotas.create(name='Tickets', size=10)
        quota.items.add(item)
        membership_type = organizer.membership_types.create(name='Member')
        rule = event.membership_discount_rules.create(
            label='Equity', membership_type=membership_type, discount_percent=25,
        )
        rule.products.add(item)
        customer = organizer.customers.create(email='member@example.org', is_verified=True, is_active=True)
        customer.set_password('password')
        customer.save()

    assert client.post('/sideburn/account/login', {
        'email': customer.email, 'password': 'password',
    }).status_code == 302
    return event, item, quota, customer, membership_type


def add_membership(shop):
    event, _, _, customer, membership_type = shop
    return customer.memberships.create(
        membership_type=membership_type,
        date_start=event.date_from - timedelta(days=1),
        date_end=event.date_from + timedelta(days=1),
    )


@pytest.mark.parametrize('with_variation', [False, True])
def test_member_sees_and_pays_equity_price(client, shop, with_variation):
    event, item, quota, customer, membership_type = shop
    with scopes_disabled():
        add_membership(shop)
        lower_rule = event.membership_discount_rules.create(
            label='Smaller discount', membership_type=membership_type, discount_percent=10,
        )
        lower_rule.products.add(item)
        if with_variation:
            variation = item.variations.create(value='Standard', default_price=120, original_price=150)
            quota.variations.add(variation)
            form_field = f'variation_{item.pk}_{variation.pk}'
            expected = Decimal('90.00')
        else:
            form_field = f'item_{item.pk}'
            expected = Decimal('75.00')

    response = client.get('/sideburn/burn/')
    assert response.status_code == 200
    product = response.context['items_by_category'][0][1][0]
    displayed = product.available_variations[0] if with_variation else product
    assert displayed.display_price.gross == expected
    assert product.original_price is None
    assert displayed.original_price is None

    assert client.post('/sideburn/burn/cart/add', {form_field: '1'}).status_code == 302
    with scopes_disabled():
        position = event.cartposition_set.get()
        assert position.price == expected
        assert client.session['carts'][position.cart_id]['pricing_customer'] == customer.pk
        assert event.checkout_sessions.get(cart_id=position.cart_id).customer_id == customer.pk
        _perform_order(
            event, [{'provider': 'banktransfer', 'info_data': {}}], [position.pk],
            customer=customer.pk, email=customer.email, locale='en', address=None,
            shown_total=expected, cart_id=position.cart_id,
        )
        order = event.orders.get()
        assert order.total == expected
        assert order.positions.get().price == expected
        assert order.payments.get().amount == expected


@pytest.mark.parametrize('with_variation', [False, True])
@pytest.mark.parametrize(('voucher_price', 'expected'), [('60.00', '60.00'), ('90.00', '75.00')])
def test_storefront_equity_price_honors_cheaper_voucher(shop, rf, with_variation, voucher_price, expected):
    event, item, quota, customer, _ = shop
    request = rf.get('/')
    request.customer = customer
    with scopes_disabled():
        add_membership(shop)
        if with_variation:
            variation = item.variations.create(value='Standard')
            quota.variations.add(variation)
        voucher = event.vouchers.create(item=item, price_mode='set', value=Decimal(voucher_price))
        items, _ = prepare_item_list_for_shop(
            event, channel=event.organizer.sales_channels.get(identifier='web'),
            voucher=voucher, customer_price_for=get_customer_pricing(event, request=request),
        )

    product = items[0]
    displayed = product.available_variations[0] if with_variation else product
    assert displayed.display_price.gross == Decimal(expected)
    assert displayed.original_price is None


@pytest.mark.parametrize('with_variation', [False, True])
def test_storefront_quote_shows_comparison_price_by_default(shop, with_variation):
    event, item, quota, _, _ = shop

    def customer_price_for(item, variation, subevent, *, price, voucher_reduced):
        return CustomerPriceOffer(Decimal('75.00'))

    with scopes_disabled():
        if with_variation:
            variation = item.variations.create(value='Standard')
            quota.variations.add(variation)
        items, _ = prepare_item_list_for_shop(
            event, channel=event.organizer.sales_channels.get(identifier='web'), customer_price_for=customer_price_for,
        )
    displayed = items[0].available_variations[0] if with_variation else items[0]
    assert displayed.display_price.gross == Decimal('75.00')
    assert displayed.original_price.gross == Decimal('100.00')


def test_ineligible_customer_pays_regular_price(client, shop):
    event, item, _, _, _ = shop
    assert client.post('/sideburn/burn/cart/add', {f'item_{item.pk}': '1'}).status_code == 302
    with scopes_disabled():
        assert event.cartposition_set.get().price == Decimal('100.00')


def test_cart_pricing_rejects_customer_from_another_organizer(shop):
    event, _, _, _, _ = shop
    with scopes_disabled():
        other = Organizer.objects.create(name='Other', slug='other')
        session = event.checkout_sessions.create(
            cart_id='other-customer', customer=other.customers.create(email='other@example.org'),
            sales_channel=event.organizer.sales_channels.get(identifier='web'), session_data={'hosted_shop': True},
        )
        assert get_customer_pricing(event, cart_id=session.cart_id) is None


def test_equity_price_excludes_addons_and_bundled_cart_lines(client, shop):
    event, item, _, customer, _ = shop
    with scopes_disabled():
        add_membership(shop)
    assert client.post('/sideburn/burn/cart/add', {f'item_{item.pk}': '1'}).status_code == 302

    with scopes_disabled():
        parent = event.cartposition_set.get()
        assert parent.line_price_gross == Decimal('75.00')
        # Keep the product eligible on its own so only the cart line context excludes it.
        line_data = {
            'cart_id': parent.cart_id,
            'item': item,
            'addon_to': parent,
            'expires': parent.expires,
            'price': Decimal('20.00'),
            'listed_price': Decimal('20.00'),
            'price_after_voucher': Decimal('20.00'),
        }
        addon = event.cartposition_set.create(**line_data)
        bundled = event.cartposition_set.create(**line_data, is_bundled=True)

        customer_price_for = get_customer_pricing(
            event, cart_id=parent.cart_id, expected_customer=customer,
        )
        assert customer_price_for is not None
        addon.update_line_price(None, [], customer_price_for=customer_price_for)
        bundled.update_line_price(None, [], customer_price_for=customer_price_for)
        parent.update_line_price(None, [bundled], customer_price_for=customer_price_for)

        assert addon.line_price_gross == Decimal('20.00')
        assert bundled.line_price_gross == Decimal('20.00')
        assert parent.line_price_gross == Decimal('80.00')


def test_disabled_plugin_leaves_storefront_and_cart_prices_alone(client, shop):
    event, item, _, _, _ = shop
    with scopes_disabled():
        add_membership(shop)
        event.plugins = ''
        event.save(update_fields=['plugins'])

    response = client.get('/sideburn/burn/')
    product = response.context['items_by_category'][0][1][0]
    assert product.display_price.gross == Decimal('100.00')
    assert client.post('/sideburn/burn/cart/add', {f'item_{item.pk}': '1'}).status_code == 302
    with scopes_disabled():
        assert event.cartposition_set.get().price == Decimal('100.00')


def test_rule_stops_applying_if_product_becomes_pay_what_you_want(client, shop):
    event, item, _, _, _ = shop
    with scopes_disabled():
        add_membership(shop)
        item.free_price = True
        item.save(update_fields=['free_price'])

    response = client.get('/sideburn/burn/')
    product = response.context['items_by_category'][0][1][0]
    assert product.display_price.gross == Decimal('100.00')
    assert client.post('/sideburn/burn/cart/add', {f'item_{item.pk}': '1'}).status_code == 302
    with scopes_disabled():
        assert event.cartposition_set.get().price == Decimal('100.00')


def test_cart_reprices_when_customer_gets_a_membership(client, shop):
    event, item, _, _, _ = shop
    client.post('/sideburn/burn/cart/add', {f'item_{item.pk}': '1'})
    with scopes_disabled():
        assert event.cartposition_set.get().price == Decimal('100.00')
        add_membership(shop)

    response = client.get('/sideburn/burn/')
    assert response.status_code == 200
    assert response.context['cart']['total'] == Decimal('75.00')
    with scopes_disabled():
        assert event.cartposition_set.get().price == Decimal('75.00')


def test_member_variation_inherits_event_date_price(client, shop):
    event, item, quota, _, _ = shop
    with scopes_disabled():
        add_membership(shop)
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        subevent = event.subevents.create(name='Burn date', date_from=event.date_from, active=True)
        SubEventItem.objects.create(subevent=subevent, item=item, price=140)
        variation = item.variations.create(value='Standard')
        quota.subevent = subevent
        quota.save(update_fields=['subevent'])
        quota.variations.add(variation)

    response = client.get(f'/sideburn/burn/{subevent.pk}/')
    assert response.status_code == 200
    product = response.context['items_by_category'][0][1][0]
    assert product.available_variations[0].display_price.gross == Decimal('105.00')
    assert client.post('/sideburn/burn/cart/add', {
        'subevent': subevent.pk, f'variation_{item.pk}_{variation.pk}': '1',
    }).status_code == 302
    with scopes_disabled():
        assert event.cartposition_set.get().price == Decimal('105.00')


def test_hosted_checkout_uses_the_member_total(client, shop):
    event, item, _, _, _ = shop
    with scopes_disabled():
        add_membership(shop)
    client.post('/sideburn/burn/cart/add', {f'item_{item.pk}': '1'})
    response = client.post('/sideburn/burn/checkout/customer/', {'customer_mode': 'login'}, follow=True)
    assert response.status_code == 200
    assert response.request['PATH_INFO'] == '/sideburn/burn/checkout/questions/'
    response = client.post('/sideburn/burn/checkout/questions/', {
        'email': 'member@example.org', 'email_repeat': 'member@example.org',
    }, follow=True)
    assert response.status_code == 200
    assert response.request['PATH_INFO'] == '/sideburn/burn/checkout/payment/'
    response = client.post('/sideburn/burn/checkout/payment/', {'payment': 'banktransfer'}, follow=True)
    assert response.status_code == 200
    assert response.request['PATH_INFO'] == '/sideburn/burn/checkout/confirm/'
    response = client.post('/sideburn/burn/checkout/confirm/', {}, follow=True)
    assert response.status_code == 200

    with scopes_disabled():
        order = event.orders.get()
        assert order.total == Decimal('75.00')
        assert order.payments.get().amount == order.total


@pytest.mark.parametrize('eligibility_change', ['membership_canceled', 'different_customer'])
def test_equity_price_is_revalidated_at_order_placement(client, shop, eligibility_change):
    event, item, _, customer, _ = shop
    with scopes_disabled():
        membership = add_membership(shop)
    client.post('/sideburn/burn/cart/add', {f'item_{item.pk}': '1'})

    with scopes_disabled():
        position = event.cartposition_set.get()
        assert position.price == Decimal('75.00')
        if eligibility_change == 'membership_canceled':
            membership.canceled = True
            membership.save(update_fields=['canceled'])
        else:
            customer = event.organizer.customers.create(email='other@example.org')

        with pytest.raises(OrderError, match='items in your cart has changed'):
            _perform_order(
                event, [{'provider': 'banktransfer', 'info_data': {}}], [position.pk],
                customer=customer.pk, email=customer.email, locale='en', address=None,
                shown_total=Decimal('75.00'), cart_id=position.cart_id,
            )
        assert not event.orders.exists()
