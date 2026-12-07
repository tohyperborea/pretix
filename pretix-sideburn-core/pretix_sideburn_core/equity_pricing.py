from decimal import Decimal

from django.db.models import Max

from pretix.base.decimal import round_decimal


def equity_products(products):
    return products.filter(
        free_price=False,
        require_voucher=False,
        bundles__isnull=True,
        seat_category_mappings__isnull=True,
        category__cross_selling_mode__isnull=True,
    ).exclude(category__is_addon=True)


def membership_product_price(sender, *, item, variation, subevent, customer, listed_price, **kwargs):
    membership_types = customer.memberships.active(subevent or sender).filter(
        testmode=sender.testmode,
    ).values('membership_type_id')
    percent = sender.membership_discount_rules.filter(
        membership_type_id__in=membership_types,
        products=item,
    ).aggregate(percent=Max('discount_percent'))['percent']
    if percent is None or not equity_products(sender.items.filter(pk=item.pk)).exists():
        return None
    return round_decimal(listed_price * (1 - percent / Decimal(100)), sender.currency)
