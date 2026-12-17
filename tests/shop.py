"""Shared builders for cart/ordering tests: sellable, priced and stocked variants."""

from apps.catalog import pricing, publishing
from apps.catalog.models import Product
from apps.inventory import receiving
from apps.kernel.money import Money
from tests.inventory.conftest import make_store, make_variants


def sellable_variants(n: int = 2, price: str = "1000.00", stock: int = 10, store=None) -> list:
    """Published product with `n` priced variants and `stock` units each in `store`."""
    ids = make_variants(n)
    for variant_id in ids:
        pricing.set_price(variant_id, Money.of(price))
    product = Product.objects.get(variants__pk=ids[0])
    publishing.publish_product(product.pk, product.version)
    store = store or make_store("warehouse")
    if stock:
        receiving.receive_stock(store.pk, [(v, stock) for v in ids])
    return ids
