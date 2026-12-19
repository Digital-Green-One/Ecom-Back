"""Shared OpenAPI problem descriptions for the ordering endpoints added after checkout."""

from drf_spectacular.utils import OpenApiResponse

PROBLEM = {"$ref": "#/components/schemas/Problem"}
CODES = {
    400: "VALIDATION_ERROR, INVALID_FILTER, IDEMPOTENCY_KEY_REQUIRED",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN, REVIEW_NOT_VERIFIED_PURCHASE",
    404: "ORDER_NOT_FOUND, PRODUCT_NOT_FOUND, REVIEW_NOT_FOUND, VARIANT_NOT_FOUND, "
    "STORE_NOT_FOUND, NOTE_NOT_FOUND",
    409: "REVIEW_ALREADY_EXISTS, STOCK_UNAVAILABLE (with `shortages`), IDEMPOTENCY_KEY_REUSED, "
    "ITEM_UNAVAILABLE",
    422: "COUPON_* (COUPON_NOT_FOUND, COUPON_EXPIRED, COUPON_EXHAUSTED, ...)",
}


def problems(*statuses: int) -> dict:
    return {s: OpenApiResponse(response=PROBLEM, description=CODES[s]) for s in statuses}
