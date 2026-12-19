from django.db.models import Q
from django.utils import timezone

from apps.content import settings_registry as registry
from apps.content.models import Banner, Collection, FaqItem, Page, Post, SystemSetting, Video

MODELS = {"pages": Page, "banners": Banner, "faqs": FaqItem, "posts": Post, "videos": Video}


def public(key: str):
    qs = MODELS[key].objects.filter(published=True)
    if key == "posts":
        qs = qs.filter(published_at__lte=timezone.now())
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


# --- Posts -------------------------------------------------------------------------------------


def public_posts(category: str | None = None, tag: str | None = None):
    qs = public("posts")
    if category:
        qs = qs.filter(category__iexact=category)
    if tag:
        # JSON list membership is not portable across SQLite/Postgres lookups: filter in Python
        # over the (small) candidate set, keeping a queryset for pagination.
        ids = [p.pk for p in qs.only("id", "tags") if tag.lower() in [t.lower() for t in p.tags]]
        qs = qs.filter(pk__in=ids)
    return qs


# --- Collections -------------------------------------------------------------------------------


def collections(only_public: bool = True, kind: str | None = None):
    qs = Collection.objects.prefetch_related("items")
    if only_public:
        qs = qs.filter(published=True)
    return qs.filter(kind=kind) if kind else qs


def collection(pk=None, slug: str | None = None, only_public: bool = False):
    qs = collections(only_public)
    return qs.filter(slug=slug).first() if slug is not None else qs.filter(pk=pk).first()


# --- System settings ---------------------------------------------------------------------------


def _stored() -> dict[str, SystemSetting]:
    return {r.key: r for r in SystemSetting.objects.all()}


def all_settings() -> list[dict]:
    stored = _stored()
    out = []
    for key, d in registry.REGISTRY.items():
        row = stored.get(key)
        out.append(
            {
                "key": key,
                "type": d.type,
                "value": row.value if row else d.default,
                "default": d.default,
                "public": d.public,
                "description": d.description,
                "version": row.version if row else None,
                "updated_at": row.updated_at if row else None,
            }
        )
    return out


def setting_value(key: str):
    d = registry.definition(key)
    row = SystemSetting.objects.filter(key=key).first()
    return row.value if row else d.default


def public_settings() -> dict:
    stored = _stored()
    return {
        key: (stored[key].value if key in stored else d.default)
        for key, d in registry.REGISTRY.items()
        if d.public
    }
