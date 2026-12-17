"""Courier registry. Tests swap the HTTP client or whole adapters via `override`."""

from apps.fulfillment.couriers.base import CourierClient
from apps.fulfillment.couriers.http import UrllibClient
from apps.fulfillment.couriers.pathao import PathaoClient
from apps.fulfillment.couriers.steadfast import SteadfastClient

_overrides: dict[str, CourierClient] = {}


def get_courier(name: str) -> CourierClient:
    if name in _overrides:
        return _overrides[name]
    http = UrllibClient()
    return {"steadfast": SteadfastClient, "pathao": PathaoClient}[name](http)


def override(name: str, client: CourierClient | None) -> None:
    if client is None:
        _overrides.pop(name, None)
    else:
        _overrides[name] = client
