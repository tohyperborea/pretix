from decimal import Decimal
from functools import partial

from django.db.models import Max

from pretix.base.decimal import round_decimal
from pretix.base.models.orders import CheckoutSession
from pretix.base.services.cart import CartManager
from pretix.base.services.pricing import get_listed_price
from pretix.base.signals import CustomerPriceOffer
from pretix.presale.views import cached_invoice_address


def get_pricing_customer(event, *, request, cart_id):
    if request is None:
        if not cart_id:
            return None
        session = CheckoutSession.objects.filter(
            event=event, cart_id=cart_id, customer__organizer_id=event.organizer_id, session_data__hosted_shop=True,
        ).select_related("customer").first()
        return session.customer if session else None

    customer = getattr(request, "customer", None)
    if not customer or customer.organizer_id != event.organizer_id:
        return None
    namespaced = request.resolver_match and request.resolver_match.kwargs.get("cart_namespace")
    if namespaced or request.GET.get("iframe") == "1":
        return None
    if cart_id:
        session, _ = CheckoutSession.objects.get_or_create(
            event=event, cart_id=cart_id,
            defaults={"sales_channel": request.sales_channel, "testmode": event.testmode},
        )
        session.customer = customer
        session.session_data["hosted_shop"] = True
        session.save(update_fields=["customer", "session_data"])
    return customer


def hosted_shop_pricing(sender, *, request, cart_id, expected_customer, **kwargs):
    customer = get_pricing_customer(sender, request=request, cart_id=cart_id)
    if customer is None or (expected_customer is not None and customer != expected_customer):
        return None
    if request is not None:
        return partial(apply_customer_price, sender, customer)
    return partial(get_customer_product_price, sender, customer)


def apply_customer_price(event, customer, item, variation, subevent, *, price, voucher_reduced):
    offer = get_customer_product_price(event, customer, item, variation, subevent)
    if offer is None:
        return CustomerPriceOffer(price)
    if variation is not None and not voucher_reduced:
        # A variation can inherit its listed price from the subevent's item override.
        return offer
    return CustomerPriceOffer(min(price, offer.price), offer.hide_comparison_price)


def bind_cart_pricing_customer(sender, *, request, cart_id, **kwargs):
    """Tie a cart with personalized prices to the authenticated customer."""
    cart_data = request.session["carts"][cart_id]
    request_customer = getattr(request, "customer", None)
    already_bound = cart_data.get("pricing_customer") == getattr(request_customer, "pk", None)
    customer = get_pricing_customer(sender, request=request, cart_id=None if already_bound else cart_id)
    if not customer or already_bound:
        return bool(customer)

    cart_data["pricing_customer"] = customer.pk
    request.session.modified = True
    return True


def reprice_hosted_cart(sender, *, request, cart_id, **kwargs):
    if bind_cart_pricing_customer(sender, request=request, cart_id=cart_id):
        CartManager(
            event=sender, cart_id=cart_id, sales_channel=request.sales_channel,
            invoice_address=cached_invoice_address(request),
        ).recompute_final_prices_and_taxes()


def equity_products(products):
    return products.filter(
        free_price=False,
        require_voucher=False,
        bundles__isnull=True,
        seat_category_mappings__isnull=True,
        category__cross_selling_mode__isnull=True,
    ).exclude(category__is_addon=True)


def get_customer_product_price(event, customer, item, variation, subevent, listed_price=None, *,
                               position=None, bundled_positions=()):
    if position is not None and (position.addon_to_id or position.is_bundled or bundled_positions):
        return None

    membership_types = customer.memberships.active(subevent or event).filter(
        testmode=event.testmode,
    ).values('membership_type_id')
    percent = event.membership_discount_rules.filter(
        membership_type_id__in=membership_types,
        products__in=equity_products(event.items.filter(pk=item.pk)),
    ).aggregate(percent=Max('discount_percent'))['percent']
    if percent is None:
        return None
    if listed_price is None:
        listed_price = get_listed_price(item, variation, subevent)
    price = round_decimal(listed_price * (1 - percent / Decimal(100)), event.currency)
    return CustomerPriceOffer(price, hide_comparison_price=True)
