"""Minimal CMS: pages, banners, FAQ. Staff edit with optimistic concurrency (`version`); the
public API only ever sees published rows. Page bodies are stored as authored (markdown/HTML);
renderers must sanitise."""

from django.db import models

from apps.kernel.models import BaseModel, VersionedModel


class Page(VersionedModel):
    slug = models.SlugField(max_length=80, unique=True)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True, default="")
    published = models.BooleanField(default=False)
    seo_title = models.CharField(max_length=70, blank=True, default="")
    seo_description = models.CharField(max_length=160, blank=True, default="")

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


class SystemSetting(VersionedModel):
    """An override of a registered setting (`apps.content.settings_registry`). The registry owns the
    key's type, default and whether it is public; a row only stores the edited JSON value."""

    key = models.CharField(max_length=80, unique=True)
    value = models.JSONField()

    class Meta:
        ordering = ["key"]


class Collection(VersionedModel):
    """A curated, ordered list (new arrivals, designer's choice, deals of the year, ...). One
    generic model replaces ecom-main's seven near-identical showcase tables: `kind` is a free
    label the storefront uses to place it."""

    slug = models.SlugField(max_length=80, unique=True)
    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=40, default="curated")
    description = models.TextField(blank=True, default="")
    image_url = models.URLField(max_length=500, blank=True, default="")
    sort_order = models.PositiveIntegerField(default=0)
    published = models.BooleanField(default=False)
    seo_title = models.CharField(max_length=70, blank=True, default="")
    seo_description = models.CharField(max_length=160, blank=True, default="")

    class Meta:
        ordering = ["sort_order", "slug"]


class CollectionItem(BaseModel):
    """One entry: a catalogue product (by id) or a free-form link card. Replaced wholesale when
    the collection is edited, so `position` is always 0..n-1."""

    collection = models.ForeignKey(Collection, on_delete=models.CASCADE, related_name="items")
    position = models.PositiveIntegerField(default=0)
    product_id = models.UUIDField(null=True, blank=True)
    title = models.CharField(max_length=200, blank=True, default="")
    image_url = models.URLField(max_length=500, blank=True, default="")
    link_url = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        ordering = ["position", "created_at"]


class Post(VersionedModel):
    """A blog article. Public only while `published` and `published_at` is not in the future."""

    slug = models.SlugField(max_length=120, unique=True)
    title = models.CharField(max_length=200)
    excerpt = models.CharField(max_length=400, blank=True, default="")
    body = models.TextField(blank=True, default="")
    cover_url = models.URLField(max_length=500, blank=True, default="")
    category = models.CharField(max_length=60, blank=True, default="")
    tags = models.JSONField(default=list, blank=True)
    author_name = models.CharField(max_length=120, blank=True, default="")
    published = models.BooleanField(default=False)
    published_at = models.DateTimeField(null=True, blank=True)
    seo_title = models.CharField(max_length=70, blank=True, default="")
    seo_description = models.CharField(max_length=160, blank=True, default="")

    class Meta:
        ordering = ["-published_at", "-created_at"]
        indexes = [models.Index(fields=["published", "-published_at"], name="post_pub_idx")]


class Video(VersionedModel):
    title = models.CharField(max_length=200)
    url = models.URLField(max_length=500)
    thumbnail_url = models.URLField(max_length=500, blank=True, default="")
    description = models.CharField(max_length=400, blank=True, default="")
    sort_order = models.PositiveIntegerField(default=0)
    published = models.BooleanField(default=False)

    class Meta:
        ordering = ["sort_order", "-created_at"]
