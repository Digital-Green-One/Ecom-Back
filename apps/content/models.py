"""Minimal CMS: pages, banners, FAQ. Staff edit with optimistic concurrency (`version`); the
public API only ever sees published rows. Page bodies are stored as authored (markdown/HTML);
renderers must sanitise."""

from django.db import models

from apps.kernel.models import VersionedModel


class Page(VersionedModel):
    slug = models.SlugField(max_length=80, unique=True)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True, default="")
    published = models.BooleanField(default=False)

    class Meta:
        ordering = ["slug"]


class Banner(VersionedModel):
    title = models.CharField(max_length=200)
    image_url = models.URLField(max_length=500)
    link_url = models.URLField(max_length=500, blank=True, default="")
    placement = models.CharField(max_length=40, default="home_hero")
    sort_order = models.PositiveIntegerField(default=0)
    published = models.BooleanField(default=False)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["placement", "sort_order", "created_at"]


class FaqItem(VersionedModel):
    question = models.CharField(max_length=300)
    answer = models.TextField()
    category = models.CharField(max_length=60, blank=True, default="")
    sort_order = models.PositiveIntegerField(default=0)
    published = models.BooleanField(default=False)

    class Meta:
        ordering = ["category", "sort_order", "created_at"]
