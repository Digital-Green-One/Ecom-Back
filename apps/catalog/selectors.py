"""Reads for the catalog module."""

from django.db.models import QuerySet

from apps.kernel.models import VersionedModel


def list_active(model: type[VersionedModel]) -> QuerySet:
    """Active rows of a master model, ordered for display where the model has an order."""
    ordering = [f for f in ("display_order", "name") if f in {x.name for x in model._meta.fields}]
    return model.objects.filter(is_active=True).order_by(*ordering, "id")
