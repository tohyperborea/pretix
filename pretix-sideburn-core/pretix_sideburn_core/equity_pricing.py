from decimal import Decimal

from django.db.models import Max

from pretix.base.decimal import round_decimal
from pretix.base.models.orders import CheckoutSession
from pretix.base.services.cart import CartManager
from pretix.base.signals import get_pricing_customer
from pretix.presale.views import cached_invoice_address


def hosted_shop_pricing_customer(sender, *, request, cart_id, **kwargs):
    if request is None:
        session = CheckoutSession.objects.filter(
            event=sender, cart_id=cart_id, session_data__hosted_shop=True,
        ).select_related("customer").first()
        return session.customer if session else None

    customer = request.customer
    namespaced = request.resolver_match and request.resolver_match.kwargs.get("cart_namespace")
    if namespaced or request.GET.get("iframe") == "1" or customer.organizer_id != sender.organizer_id:
        return None
    if cart_id:
        session, _ = CheckoutSession.objects.get_or_create(
            event=sender, cart_id=cart_id,
            defaults={"sales_channel": request.sales_channel, "testmode": sender.testmode},
        )
        session.customer = customer
        session.session_data["hosted_shop"] = True
        session.save(update_fields=["customer", "session_data"])
    return customer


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


def membership_product_price(sender, *, item, variation, subevent, customer, listed_price,
                             position=None, bundled_positions=(), **kwargs):
    if position is not None and (position.addon_to_id or position.is_bundled or bundled_positions):
        return None

    membership_types = customer.memberships.active(subevent or sender).filter(
        testmode=sender.testmode,
    ).values('membership_type_id')
    percent = sender.membership_discount_rules.filter(
        membership_type_id__in=membership_types,
        products__in=equity_products(sender.items.filter(pk=item.pk)),
    ).aggregate(percent=Max('discount_percent'))['percent']
    if percent is None:
        return None
    return round_decimal(listed_price * (1 - percent / Decimal(100)), sender.currency)
