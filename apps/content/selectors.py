from django.db.models import Q
from django.utils import timezone

from apps.content.models import Banner, FaqItem, Page

MODELS = {"pages": Page, "banners": Banner, "faqs": FaqItem}


def public(key: str):
    qs = MODELS[key].objects.filter(published=True)
    if key == "banners":
        now = timezone.now()
        qs = qs.filter(Q(starts_at__isnull=True) | Q(starts_at__lte=now)).filter(
            Q(ends_at__isnull=True) | Q(ends_at__gt=now)
        )
    return qs


def admin(key: str):
    return MODELS[key].objects.all()


def get(key: str, pk=None, slug: str | None = None, only_public: bool = False):
    qs = public(key) if only_public else admin(key)
    return qs.filter(slug=slug).first() if slug is not None else qs.filter(pk=pk).first()
