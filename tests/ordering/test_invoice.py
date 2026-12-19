import pytest
from reportlab import rl_config

from apps.kernel.money import Money
from tests.catalog.conftest import client_for
from tests.ordering.conftest import ADDRESS, API, checkout, fill_cart, place, staff

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _plain_pdf(monkeypatch):
    monkeypatch.setattr(rl_config, "pageCompression", 0)  # readable text streams in assertions


def test_owner_downloads_invoice_with_snapshot_data(variants):
    from apps.catalog import pricing

    user = client_for("customer")
    order = place(user, variants[0], 2)
    pricing.set_price(variants[0], Money.of("999.00"))  # later price changes never reach it
    response = user.get(f"{API}/orders/{order['id']}/invoice")
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert f"invoice-{order['number']}.pdf" in response["Content-Disposition"]
    assert response["Cache-Control"] == "private, no-store"
    body = response.content
    assert body.startswith(b"%PDF")
    for text in (order["number"], "Rahim Uddin", "BDT 200.00", "BDT 300.00", "Cash on delivery"):
        assert text.encode() in body
    assert b"999.00" not in body


def test_invoice_scope_is_owner_or_staff(variants, store):
    owner, other = client_for("customer"), client_for("customer")
    order = place(owner, variants[0], 1)
    url = f"{API}/orders/{order['id']}/invoice"
    assert client_for(None).get(url).status_code == 401
    assert other.get(url).status_code == 404  # not 403
    assert staff("support").get(url).status_code == 200
    assert client_for("warehouse", [store.pk]).get(url).status_code == 200
    from tests.inventory.conftest import make_store

    assert client_for("warehouse", [make_store().pk]).get(url).status_code == 404
    assert owner.get(f"{API}/orders/not-an-id/invoice").status_code == 404


def test_guest_downloads_invoice_by_number_and_phone(variants):
    guest = client_for(None)
    token = guest.post(
        f"{API}/cart/lines", {"variant": str(variants[0]), "qty": 1}, format="json"
    ).json()["cart_token"]
    order = checkout(guest, HTTP_X_CART_TOKEN=token).json()
    url = f"{API}/orders/track/invoice"
    ok = guest.get(url, {"number": order["number"], "phone": ADDRESS["phone"]})
    assert ok.status_code == 200 and ok.content.startswith(b"%PDF")
    assert guest.get(url, {"number": order["number"], "phone": "01999999999"}).status_code == 404
    assert guest.get(url, {"number": order["number"]}).status_code == 400


def test_special_characters_do_not_break_the_pdf(variants):
    user = client_for("customer")
    fill_cart(user, variants[0], 1)
    response = checkout(user, body={"note": '<b>বাংলা</b> & "quotes"', "customer_name": "A & B <C>"})
    assert response.status_code == 201
    pdf = user.get(f"{API}/orders/{response.json()['id']}/invoice")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_accept_header_never_causes_406(variants):
    user = client_for("customer")
    order = place(user, variants[0], 1)
    url = f"{API}/orders/{order['id']}/invoice"
    assert user.get(url, HTTP_ACCEPT="application/pdf").status_code == 200
    assert user.get(url, HTTP_ACCEPT="text/html,application/xhtml+xml,*/*;q=0.8").status_code == 200
    absent = "00000000-0000-4000-8000-000000000000"  # random ids end in "0" one time in sixteen
    missing = user.get(f"{API}/orders/{absent}/invoice", HTTP_ACCEPT="application/pdf")
    assert missing.status_code == 404 and missing["Content-Type"].startswith(
        "application/problem+json"
    )
