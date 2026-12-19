from decimal import Decimal

import pytest

from apps.catalog import seeds as catalog_seeds
from apps.inventory import contracts, seeds
from apps.inventory.models import StockLevel, Store

pytestmark = [pytest.mark.db, pytest.mark.django_db]


def test_seed_inventory_idempotent_and_visible_through_contracts():
    catalog_seeds.seed_catalog()
    first = seeds.seed_inventory()
    assert first == {"stores": 2, "stock_lines": 36}  # 18 sellable variants x 2 stores
    assert Store.objects.count() == 2 and StockLevel.objects.count() == 36
    assert set(seeds.seed_inventory().values()) == {0}
    in_stock = contracts.in_stock_variant_ids()
    assert len(in_stock) == 18


def test_seed_inventory_without_catalog_only_creates_stores():
    assert seeds.seed_inventory() == {"stores": 2, "stock_lines": 0}


def test_seed_dev_data_runs_all_seeders_and_still_refuses_without_debug(settings):
    from io import StringIO

    from django.core.management import CommandError, call_command

    from apps.catalog.models import Product

    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        call_command("seed_dev_data", "--core", stdout=StringIO())
    assert Product.objects.count() == 0 and Store.objects.count() == 0
    settings.DEBUG = True
    call_command("seed_dev_data", "--core", stdout=StringIO())
    call_command("seed_dev_data", "--core", stdout=StringIO())
    assert Product.objects.count() == 12 and Store.objects.count() == 2
    from apps.fulfillment import contracts as fulfillment
    from apps.fulfillment.models import PickupPoint, ShippingZone

    assert ShippingZone.objects.count() == 2 and PickupPoint.objects.count() == 1
    assert PickupPoint.objects.get().store_id is not None
    quote = fulfillment.quote_delivery("Dhaka", Decimal("1000"))
    assert quote.zone == "Inside Dhaka"
    assert {o.method: o.fee for o in quote.options if o.available} == {
        "standard": Decimal("60.00"),
        "urgent": Decimal("160.00"),
        "pickup": Decimal("0.00"),
    }
    assert fulfillment.quote_delivery("Sylhet", Decimal("1000")).zone == "Outside Dhaka"
