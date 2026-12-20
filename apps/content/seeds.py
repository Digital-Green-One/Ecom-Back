# ruff: noqa: E501
"""Demo CMS content for local development (idempotent, dev only): pages, banners, FAQ,
collections, blog posts, videos and system settings. Rows are keyed by slug (or title / question)
and created through the content services, so they are audited like staff edits."""

import uuid
from datetime import timedelta

from apps.content import selectors, services
from apps.content.models import Banner, Collection, FaqItem, Page, Post, Video
from apps.identity import contracts as identity
from apps.kernel.seeding import days_ago

STORE = "http://localhost:3000"
PHOTO = "https://picsum.photos/seed/{key}/{w}/{h}"

PAGES = (
    (
        "about",
        "About us",
        True,
        "We are a small Dhaka label that celebrates handloom: Tangail jamdani, tant, muslin and "
        "everyday cotton, cut for the way people actually dress.\n\nEvery piece is demo content.",
    ),
    (
        "terms",
        "Terms & conditions",
        True,
        "By placing an order you agree to these terms. Prices include VAT. We may cancel an order "
        "if an item is out of stock; any payment is refunded in full.",
    ),
    (
        "privacy",
        "Privacy policy",
        True,
        "We store only what we need to deliver your order: name, phone, address and email. We never "
        "sell your data. You can ask for your data to be deleted at any time.",
    ),
    (
        "shipping-policy",
        "Shipping & delivery",
        True,
        "Inside Dhaka: 1-2 working days. Outside Dhaka: 3-5 working days. Cash on delivery is "
        "available everywhere. Free delivery on large orders.",
    ),
    (
        "returns-exchanges",
        "Returns & exchanges",
        True,
        "Unworn items can be returned within 7 days of delivery. Custom-fit pieces are made to "
        "measure and can only be exchanged for a fit issue.",
    ),
    (
        "size-guide",
        "Size guide",
        True,
        "Measure bust, waist and hip in centimetres and compare with the chart. For the best fit, "
        "save a measurement profile in your account and choose custom fit on supported products.",
    ),
    ("careers", "Careers", False, "We are not hiring yet. This page is an unpublished draft."),
)
# (title, placement, sort, published, starts days ago, ends days ahead or None)
BANNERS = (
    ("Eid collection is here", "home_hero", 1, True, None, None, "/collections/eid-edit"),
    (
        "Handloom sarees, woven in Tangail",
        "home_hero",
        2,
        True,
        None,
        None,
        "/collections/bridal-picks",
    ),
    ("New arrivals this week", "home_hero", 3, True, None, None, "/collections/new-arrivals"),
    ("Free delivery over 4000", "home_strip", 1, True, None, None, "/products"),
    ("Winter preview (draft)", "home_hero", 4, False, None, None, "/products"),
    ("Boishakh sale (ended)", "home_hero", 5, True, -40, -30, "/products"),
)
FAQS = (
    (
        "Orders",
        "How do I track my order?",
        "Open Track order, enter your order number and phone, and you will see every step.",
    ),
    (
        "Orders",
        "Can I change my order after placing it?",
        "Contact support within an hour of ordering; once it is packed we cannot change it.",
    ),
    (
        "Delivery",
        "How long does delivery take?",
        "1-2 working days inside Dhaka and 3-5 outside. Urgent delivery is available in Dhaka.",
    ),
    (
        "Delivery",
        "Do you offer pickup?",
        "Yes: collect from our Dhaka Flagship store. Choose Pickup at checkout.",
    ),
    (
        "Payments",
        "Which payment methods do you accept?",
        "Cash on delivery, online payment (SSLCommerz / Stripe) and your wallet balance.",
    ),
    (
        "Payments",
        "How does the wallet work?",
        "Top up with bKash/Nagad/bank transfer or online; spend it at checkout. Withdrawals go back "
        "to your account after review.",
    ),
    (
        "Returns",
        "What is your return policy?",
        "Unworn items can be returned within 7 days. See Returns & exchanges for details.",
    ),
    (
        "Returns",
        "How fast are refunds?",
        "Gateway refunds take 5-7 working days; wallet refunds are instant.",
    ),
    (
        "Custom fit",
        "What is custom fit?",
        "Save your measurements once, then pick custom fit on supported products and we tailor to you.",
    ),
    (
        "Custom fit",
        "How long does a tailored piece take?",
        "Allow 7-10 working days on top of the normal delivery time.",
    ),
)
# (slug, title, kind, description, product-name predicate words)
COLLECTIONS = (
    (
        "new-arrivals",
        "New arrivals",
        "new_arrivals",
        "Fresh this week.",
        ("Saree", "Panjabi", "Cardigan"),
    ),
    (
        "eid-edit",
        "The Eid edit",
        "seasonal",
        "Festive pieces for Eid.",
        ("Panjabi", "Anarkali", "Gown"),
    ),
    (
        "bridal-picks",
        "Bridal picks",
        "curated",
        "Silk, muslin and jamdani for the big day.",
        ("Saree", "Lehenga"),
    ),
    (
        "deals",
        "Deals of the season",
        "deals",
        "Selected styles at a better price.",
        ("Kurti", "Shirt", "Scarf"),
    ),
)
POSTS = (
    (
        "how-to-style-a-jamdani-saree",
        "How to style a jamdani saree",
        "Style guide",
        40,
        True,
        "Pair it with a plain blouse and let the weave do the talking.",
    ),
    (
        "caring-for-handloom-cotton",
        "Caring for handloom cotton",
        "Care",
        33,
        True,
        "Cold wash, dry in shade, iron on the reverse.",
    ),
    (
        "eid-outfit-ideas-2026",
        "Eid outfit ideas",
        "Style guide",
        21,
        True,
        "Five festive looks from our Eid edit.",
    ),
    (
        "meet-the-weavers-of-tangail",
        "Meet the weavers of Tangail",
        "Stories",
        14,
        True,
        "A day at the looms that make our sarees.",
    ),
    (
        "measuring-yourself-at-home",
        "Measuring yourself at home",
        "Guides",
        7,
        True,
        "Three minutes, a tape and a friend: how to take your measurements.",
    ),
    ("winter-preview-draft", "Winter preview (draft)", "News", 0, False, "Not published yet."),
    (
        "boishakh-lookbook-scheduled",
        "Boishakh lookbook (scheduled)",
        "News",
        -30,
        True,
        "Goes live in a month.",
    ),
)
VIDEOS = (
    ("Behind the scenes: a jamdani loom", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
    ("Styling three ways: the cotton kurti", "https://www.youtube.com/watch?v=9bZkp7q19f0"),
    ("Custom fit in 60 seconds", "https://www.youtube.com/watch?v=3JZ_D3ELwOQ"),
    ("Eid collection lookbook", "https://www.youtube.com/watch?v=kJQP7kiw5Fk"),
)
SETTINGS = {
    "site.name": "Nilima & Co. (demo)",
    "site.tagline": "Handloom fashion from Dhaka",
    "contact.email": "demo-hello@example.test",
    "contact.phone": "01000-000000",
    "contact.address": "House 1, Road 1, Gulshan, Dhaka (demo address)",
    "contact.hours": "Sat-Thu 10:00-20:00",
    "contact.whatsapp": "+8801000000000",
    "social.facebook": "https://facebook.com/demo.shop",
    "social.instagram": "https://instagram.com/demo.shop",
    "social.youtube": "https://youtube.com/@demo-shop",
    "shop.shipping_notice": "Free delivery on orders over 5000 inside Dhaka.",
    "newsletter.double_opt_in": True,
    "support.notify_email": "demo-support@example.test",
}


def _backfill_seo() -> None:
    """Fill blank SEO text from the title and summary; never overwrites an edited value."""
    for model, summary in ((Page, None), (Post, "excerpt"), (Collection, "description")):
        for row in model.objects.filter(seo_title="") | model.objects.filter(seo_description=""):
            text = (getattr(row, summary) if summary else "") or f"{row.title} - Else handloom."
            model.objects.filter(pk=row.pk).update(
                seo_title=row.seo_title or row.title[:70],
                seo_description=row.seo_description or text[:160],
            )


def seed_content(actors: dict[str, uuid.UUID], product_ids: dict[str, uuid.UUID]) -> dict[str, int]:
    made = dict.fromkeys(
        ("pages", "banners", "faqs", "collections", "posts", "videos", "settings"), 0
    )
    actor = identity.get_actor(actors["admin"])

    for slug, title, published, body in PAGES:
        if not Page.objects.filter(slug=slug).exists():
            services.create(
                actor, "pages", {"slug": slug, "title": title, "body": body, "published": published}
            )
            made["pages"] += 1

    for title, placement, sort, published, start, end, link in BANNERS:
        if not Banner.objects.filter(title=title).exists():
            services.create(
                actor,
                "banners",
                {
                    "title": title,
                    "image_url": PHOTO.format(
                        key=title.split()[0].lower() + str(sort), w=1600, h=600
                    ),
                    "link_url": link,
                    "placement": placement,
                    "sort_order": sort,
                    "published": published,
                    "starts_at": days_ago(0) + timedelta(days=start) if start is not None else None,
                    "ends_at": days_ago(0) + timedelta(days=end) if end is not None else None,
                },
            )
            made["banners"] += 1
        else:
            # Older seeds stored an absolute localhost URL, which jumps to another port.
            Banner.objects.filter(title=title, link_url__startswith=STORE).update(link_url=link)

    for order, (category, question, answer) in enumerate(FAQS):
        if not FaqItem.objects.filter(question=question).exists():
            services.create(
                actor,
                "faqs",
                {
                    "question": question,
                    "answer": answer,
                    "category": category,
                    "sort_order": order,
                    "published": True,
                },
            )
            made["faqs"] += 1

    for order, (slug, title, kind, description, words) in enumerate(COLLECTIONS):
        if Collection.objects.filter(slug=slug).exists():
            continue
        picks = [pid for name, pid in sorted(product_ids.items()) if any(w in name for w in words)][
            :8
        ]
        services.create_collection(
            actor,
            {
                "slug": slug,
                "title": title,
                "kind": kind,
                "description": description,
                "image_url": PHOTO.format(key=slug, w=1200, h=800),
                "sort_order": order,
                "published": True,
                "items": [{"product_id": pid} for pid in picks]
                + [
                    {
                        "title": "See everything",
                        "link_url": "/products",
                        "image_url": PHOTO.format(key="all", w=600, h=600),
                    }
                ],
            },
        )
        made["collections"] += 1

    for slug, title, category, age, published, excerpt in POSTS:
        if Post.objects.filter(slug=slug).exists():
            continue
        services.create(
            actor,
            "posts",
            {
                "slug": slug,
                "title": title,
                "category": category,
                "excerpt": excerpt,
                "body": f"{excerpt}\n\nThis is demo article text for the blog.\n\nSecond paragraph.",
                "cover_url": PHOTO.format(key=slug, w=1200, h=675),
                "tags": [category.lower(), "handloom"],
                "author_name": "The Editorial Team",
                "published": published,
                "published_at": days_ago(age) if published else None,
            },
        )
        made["posts"] += 1

    _backfill_seo()

    for order, (title, url) in enumerate(VIDEOS):
        if not Video.objects.filter(title=title).exists():
            services.create(
                actor,
                "videos",
                {
                    "title": title,
                    "url": url,
                    "thumbnail_url": PHOTO.format(key=f"video{order}", w=640, h=360),
                    "description": "Demo video.",
                    "sort_order": order,
                    "published": True,
                },
            )
            made["videos"] += 1

    current = {k: selectors.setting_value(k) for k in SETTINGS}
    changed = {k: v for k, v in SETTINGS.items() if current[k] != v}
    if changed:
        services.update_settings(actor, changed)
        made["settings"] += len(changed)
    return made
