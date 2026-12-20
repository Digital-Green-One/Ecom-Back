"""Models for the marketing module. Private to the module: no cross-module foreign keys."""

from django.db import models

from apps.kernel.models import BaseModel, VersionedModel


class TrackingProvider(VersionedModel):
    """One row per ad platform (`meta`, `google`, `tiktok`), created lazily. Only public values
    live here (the Pixel / GA4 id); server-side API tokens come from the environment."""

    provider = models.CharField(max_length=20, unique=True)
    enabled = models.BooleanField(default=False)
    public_id = models.CharField(max_length=40, blank=True, default="")
    extra = models.CharField(max_length=100, blank=True, default="")  # e.g. Google Ads label

    class Meta:
        ordering = ["provider"]


class SentEvent(BaseModel):
    """A conversion already delivered to a provider; (provider, event_id) is sent at most once."""

    provider = models.CharField(max_length=20)
    event_id = models.CharField(max_length=80)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "event_id"], name="marketing_sent_uniq")
        ]
