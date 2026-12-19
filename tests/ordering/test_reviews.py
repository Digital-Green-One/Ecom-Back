import pytest
from django.utils import timezone

from apps.catalog.models import Product
from apps.ordering.models import Review
from tests.catalog.conftest import client_for
from tests.ordering.conftest import API, place, staff
from tests.ordering.test_lifecycle import advance

pytestmark = pytest.mark.django_db
BODY = {"rating": 4, "title": "Nice", "body": "Fits well"}


@pytest.fixture
def bought(variants):
    """A customer with a delivered order, and the product's review URL."""
    customer = client_for("customer")
    order = place(customer, variants[0], 1)
    advance(staff(), order, "confirmed", "packed", "shipped", "delivered")
    product = Product.objects.get(variants__pk=variants[0]).pk
    return customer, f"{API}/products/{product}/reviews", product


def test_images_are_validated_and_stored(bought):
    customer, url, _ = bought
    for bad in (
        ["javascript:alert(1)"],
        ["ftp://x.test/a.png"],
        ["not a url"],
        [f"https://x.test/{i}.png" for i in range(6)],
        ["https://x.test/" + "a" * 500],
    ):
        assert customer.post(url, {**BODY, "images": bad}, format="json").status_code == 400
    good = ["https://cdn.test/a.jpg", "http://cdn.test/b.jpg"]
    created = customer.post(url, {**BODY, "images": good}, format="json")
    assert created.status_code == 201 and created.json()["images"] == good
    assert created.json()["status"] == "approved"
    assert client_for(None).get(url).json()["results"][0]["images"] == good


def test_my_reviews_edit_and_delete_are_private(bought):
    customer, url, _ = bought
    review = customer.post(url, BODY, format="json").json()
    mine = customer.get(f"{API}/me/reviews").json()["results"]
    assert [r["id"] for r in mine] == [review["id"]]
    assert client_for("customer").get(f"{API}/me/reviews").json()["results"] == []
    other = client_for("customer")
    assert (
        other.patch(f"{API}/reviews/{review['id']}", {"rating": 1}, format="json").status_code
        == 404
    )
    assert other.delete(f"{API}/reviews/{review['id']}").status_code == 404
    edited = customer.patch(
        f"{API}/reviews/{review['id']}",
        {"rating": 5, "images": ["https://cdn.test/c.jpg"]},
        format="json",
    )
    assert edited.status_code == 200 and edited.json()["rating"] == 5
    assert edited.json()["title"] == "Nice"
    assert customer.delete(f"{API}/reviews/{review['id']}").status_code == 204
    assert customer.get(f"{API}/me/reviews").json()["results"] == []
    assert client_for(None).get(f"{API}/me/reviews").status_code == 401


def test_hide_and_approve_control_visibility(bought):
    customer, url, product = bought
    review = customer.post(url, BODY, format="json").json()
    rid = f"{API}/admin/reviews/{review['id']}"
    assert customer.post(f"{rid}/hide").status_code == 403
    assert client_for("warehouse").get(f"{API}/admin/reviews").status_code == 403
    moderator = staff("support")
    hidden = moderator.post(f"{rid}/hide")
    assert hidden.status_code == 200 and hidden.json()["status"] == "hidden"
    assert hidden.json()["moderated_by"] is not None
    assert client_for(None).get(url).json()["results"] == []
    assert customer.get(f"{API}/me/reviews").json()["results"][0]["status"] == "hidden"
    assert moderator.post(f"{rid}/hide").status_code == 200  # repeat is a no-op
    queue = moderator.get(f"{API}/admin/reviews?status=hidden").json()["results"]
    assert [r["id"] for r in queue] == [review["id"]] and queue[0]["order_id"]
    assert moderator.get(f"{API}/admin/reviews?status=approved").json()["results"] == []
    assert moderator.post(f"{rid}/approve").json()["status"] == "approved"
    assert len(client_for(None).get(url).json()["results"]) == 1
    assert moderator.get(f"{API}/admin/reviews?status=bogus").status_code == 400
    missing = moderator.post(f"{API}/admin/reviews/{product}/approve")
    assert missing.status_code == 404 and missing.json()["code"] == "REVIEW_NOT_FOUND"
    assert moderator.post(f"{API}/admin/reviews/not-an-id/hide").status_code == 404


def test_moderated_shop_holds_new_and_edited_reviews(bought, settings):
    settings.ORDERING_REVIEWS_MODERATED = True
    customer, url, _ = bought
    review = customer.post(url, BODY, format="json").json()
    assert review["status"] == "pending"
    assert client_for(None).get(url).json()["results"] == []
    staff("manager").post(f"{API}/admin/reviews/{review['id']}/approve")
    assert len(client_for(None).get(url).json()["results"]) == 1
    edited = customer.patch(f"{API}/reviews/{review['id']}", {"body": "Changed"}, format="json")
    assert edited.json()["status"] == "pending"
    assert client_for(None).get(url).json()["results"] == []
    assert Review.objects.get().moderated_at <= timezone.now()
