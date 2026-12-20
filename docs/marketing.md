# Marketing & tracking

Light module (`apps/marketing`) for ad pixels and server-side purchase events.

**What it does**
- Admin (roles `admin`, `manager`) turns a provider (`meta`, `google`, `tiktok`) on/off and sets its
  public id (Meta Pixel digits, GA4 `G-…` / Ads `AW-…`, TikTok alphanumeric) via
  `GET /api/v1/marketing/providers` and `PATCH /api/v1/marketing/providers/{provider}` (`If-Match`).
- The storefront reads `GET /api/v1/marketing/config` (public, cached 60s, enabled providers only) and
  loads the pixels. **Consent is handled by the storefront**: load pixels only after the visitor agrees.
- Server-side Purchase (Meta Conversions API today; Google/TikTok are stubs, `server_side = False`).
  Add a platform by filling `apps/marketing/providers/<name>.py`.

**When a purchase is sent** (once per order and provider, event id `order-<order_id>`):
cash-on-delivery orders at `order.placed`; online-payment orders at `order.confirmed` (only after
the payment is captured). Use the same event id in the browser pixel so Meta dedupes both.
Failures are logged and never break an order; they are not retried.

**Environment** (never returned by any API; blank = no server-side sending)
- `META_CAPI_ACCESS_TOKEN`: Conversions API token (Events Manager > Settings).
- `META_CAPI_TEST_EVENT_CODE`: optional; events then appear under Events Manager > Test events.

**Test with Meta Test Events**: set both variables, enable Meta with your Pixel id, place an order,
and watch Test events for a `Purchase` with the order's event id. Unset the test code for production.

**Product feed** (Google Merchant Center and Meta Catalog; public, no auth, `Cache-Control: public, max-age=3600`)
- `GET /api/v1/marketing/feed/google.xml` (RSS 2.0, `g:` namespace) and
  `GET /api/v1/marketing/feed/meta.csv`. Source: `apps/marketing/feed/`.
- One item per active variant of an active product that has an image and a current price.
  Fields: `id` (variant id), `item_group_id` (product id), title, description (plain text, 5000 max),
  link (`<MARKETING_FEED_STOREFRONT_URL>/products/<slug>`), image_link (primary image), availability
  (`in stock` when inventory available > 0), price (`123.00 BDT`), brand, condition `new`, color, size, gtin (barcode).
- Env: `MARKETING_FEED_STOREFRONT_URL` (public shop origin). Blank = both URLs answer 503 `FEED_NOT_CONFIGURED`.
- Submit: Merchant Center > Products > Feeds > add a primary feed > *Scheduled fetch* with the google.xml URL.
  Meta Commerce Manager > Catalog > Data sources > *Data feed* > *Scheduled feed* with the meta.csv URL.
- Matching: Meta events use `content_type: product_group` with the product id, which matches the feed's
  `item_group_id`. Google and TikTok catalog matching by product id is not set up (their pixels still
  report conversions normally).

Google (GA4 / Ads) is browser-only (gtag.js after consent), so `providers/google.py` stays a no-op.
Full owner/admin/dev guide: `docs/marketing.md` in the parent repo.
