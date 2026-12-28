# Backend (Django + DRF)

Modular-monolith API for the retail platform: identity/auth, audit log, a transactional outbox, and
the shared kernel (Money, idempotency, error format). Runs on **SQLite** out of the box
(Postgres is the production target). Design: [`../docs/specs/`](../docs/specs/), plans:
[`../docs/plans/`](../docs/plans/).

## Prerequisites

- Python 3.12 and [uv](https://docs.astral.sh/uv/) (`uv sync` creates the virtualenv for you)
- Nothing else for local development: no Postgres, Redis or Docker needed (Docker is optional, see
  [Docker: Postgres and Redis](#docker-postgres-and-redis))

## Run it locally (first time)

```sh
cd backend
cp .env.example .env            # sets DJANGO_SECRET_KEY=change-me, fine for local dev
uv sync                         # install dependencies
uv run python manage.py migrate # create the SQLite database (backend/db.sqlite3)
uv run python manage.py seed_dev_data   # demo users, see below
uv run python manage.py runserver       # http://127.0.0.1:8000
```

Check it is up: `curl http://127.0.0.1:8000/api/v1/health` -> `{"status":"ok","db":"ok"}`.
OpenAPI schema (JSON): `http://127.0.0.1:8000/api/v1/schema/`.

Then start the frontend (see [`../frontend/README.md`](../frontend/README.md)); it talks to this
server on port 8000.

## Demo data / seeding

```sh
uv run python manage.py migrate
uv run python manage.py seed_dev_data                      # everything below, idempotent (~30 s)
uv run python manage.py seed_dev_data --password 'Mine-Pass-123'   # your own password for NEW users
uv run python manage.py seed_dev_data --core               # only the original minimal set
```

Refuses to run unless `DEBUG` is on (`config.settings.dev`), so it can never create well-known
credentials in production. Safe to re-run: every row has a deterministic key (codes, slugs,
`demo-...@example.test` emails, a `[demo-NN]` marker at the end of each demo order's note), so a
second run creates nothing. To start over: stop the server, `rm db.sqlite3`, `migrate`, seed again.

**What you get** (about 60 days of history, so charts have a shape): 28 users (every staff role
with store scopes, 14 customers: verified / unverified email, no email, one suspended, saved
addresses and measurement profiles), 42 products (variants, placeholder images, price history,
barcodes, custom-fit, draft and archived), 4 stores with receipts, adjustments, transfers in every
status, stock counts and low-stock items, coupons in every state plus campaigns, ~44 online orders
(every status, COD / online / wallet-paid, guest, custom-fit with measurement snapshots, pickup)
and 7 POS sales with staff notes and reviews (some with images, some hidden), shipments through
Steadfast / Pathao / manual with tracking histories and COD collected / remitted, online payments
(captured / failed / cancelled / flagged / pending) and refunds, wallet top-ups in every state,
withdrawals in every state with holds, payout batches (draft, submitted, approved, paid,
cancelled) and exchange-rate history, a chart of accounts with vendors, purchases, expenses,
employees, two payroll runs and posted/reversed journals (trial balance, P&L and daily cash show
real numbers), CMS pages / banners / FAQ / collections / posts / videos / settings, support tickets
and contact inquiries, an email log, preferences and newsletter subscribers, sample documents with
extracted text (searchable) and a few assistant conversations with tool calls.

**How it is made.** Each module has a `seeds.py` exposed only through its `contracts.py`
(import-linter forbids importing it directly); `seed_dev_data` calls them in dependency order.
Seeders use the modules' real services, so ledgers, audit rows, events and invariants are honoured,
and `apps/kernel/seeding.py` back-dates what each step creates (events first, so accounting
journals and notifications carry the right dates; append-only tables keep real time). Nothing
leaves the machine: the Resend adapter is disabled while seeding (sent / failed log rows come from
a fake client), payments and couriers use in-process fakes, the assistant uses a scripted model.
Sample documents are written to `MEDIA_ROOT/documents` and are visible because `DOCUMENT_ENABLED`
defaults to on in dev (it stays off by default everywhere else).

### Demo logins (dev only)

Password for every demo user: **`Demo-Pass-12345`** (the `DEFAULT_PASSWORD` constant in
`apps/identity/seeds.py`; or whatever you pass as `--password` on the first run). Log in with the
mobile number (any format works). Back office (`frontend-admin`) takes staff; storefront
(`frontend`) takes customers.

| Role | Mobile | Name | Stores |
|---|---|---|---|
| admin | `01700000001` | Admin | all |
| manager | `01700000002` | Manager | all |
| manager | `01700000011` | Shirin Akter | all |
| finance | `01700000003`, `01700000013` | Finance, Abdul Karim | all |
| support | `01700000004`, `01700000014` | Support, Mitali Das | all |
| warehouse | `01700000005` | Warehouse | Dhaka Flagship, Central Warehouse |
| warehouse | `01700000015` | Rubel Mia | Central Warehouse, Chattogram |
| cashier | `01700000006` | Cashier | Dhaka Flagship |
| cashier | `01700000016` | Sumi Khatun | Chattogram Showroom |
| cashier | `01700000017` | Nayeem Hasan | Dhanmondi Pop-up |
| customer | `01711000001` | Customer 1 (many orders, wallet, reviews) | n/a |
| customer | `01711000002` | Customer 2 (wallet + online orders) | n/a |
| customer | `01711100001` to `01711100013` | Tahmina Akter, Rafiq Hasan, ... (orders, carts, wishlists, tickets) | n/a |
| customer | `01711100014` | Jahid Alam (suspended: cannot sign in) | n/a |

Customers `01711100004`, `06`, `10`, `12` and `13` never order: they keep an open cart (and, for
some, a wishlist). Emails: verified for `01711100001/02/03/05/07/09/11/13`, unverified for
`...04/08/12` and for Customers 1 and 2, none for `...06/10/14`.
Everything uses `@example.test` / `@demo.local` addresses and fake phone numbers, never real ones.

### Other ways to create a user

```sh
# a customer through the public API (no registration page in the frontend yet)
curl -X POST http://127.0.0.1:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"mobile":"01712345678","password":"ChangeMe-12345"}'

# a staff user (roles: admin, manager, finance, support, warehouse, cashier)
uv run python manage.py shell
>>> from apps.identity.models import User
>>> from apps.identity.services import assign_staff_role
>>> u = User.objects.create_superuser("01799999999", "Admin-Pass-12345")
>>> assign_staff_role(u, "admin", [])
```

## Accounting model

`apps/accounting` is double-entry bookkeeping. Every posting is a balanced, append-only journal
entry (`source_key` makes it idempotent; a mistake is fixed by a reversal, never an edit). It is built
from small modules:

| Module | What it owns |
| --- | --- |
| `chart.py`, `roles.py` | Chart of accounts as a tree (max 5 levels, cycle-proof). Header accounts group, only postable leaves take lines. `normal_side` is derived from the type; an account with postings cannot change type. A **system role** (`cash`, `receivable`, `vat_payable`, `retained_earnings`, ...) is a unique, stable name for the account a posting needs, so nothing hard-codes account 1100. |
| `periods.py` | Fiscal years with monthly periods (open / closed / locked). Posting needs an open period (`PERIOD_CLOSED`) inside a fiscal year (`NO_FISCAL_YEAR`). **Event postings are never dropped**: into a closed period they roll to the next open period, dated its first day, with a memo note. Lock and reopening a locked period need admin. Year-end close posts one `yearend:` entry that moves revenue and expense to retained earnings and closes the periods (P&L ignores closing entries). |
| `tax.py` | Tax codes (percent rate, output/input, optional own VAT account, validity). Sales split net revenue and output VAT from the order's snapshotted `vat_total`; purchases and expenses take an optional input tax code (amounts are VAT-inclusive). The taxable line carries `tax_code` and `tax_amount`; the VAT return reads those tags. Refunds post gross (refund VAT is not reversed). |
| `rules.py`, `default_rules.py` | Posting rules: which accounts (by role) and which amount source (`total`, `net`, `vat`, `refund_amount`, ...) each event journals. Rules are versioned (an edit adds a version for new events only), validated symbolically (debit sources must equal credit sources), matched by priority and plain equality conditions on allowlisted payload keys, and previewed with a dry run. No expressions are evaluated. The migration seeds rules that reproduce the original postings. No active rule for an event -> `POSTING_RULE_MISSING` is recorded on the inbox event and retried. |
| `ledger_reports.py`, `selectors.py` | General ledger (running balance, CSV), balance sheet (as of a date, with current-period earnings), trial balance, P&L (all period-aware), daily cash, VAT return (CSV). |

Everything in `/api/v1/accounting/*` is finance/admin only; masters use `If-Match` versioning and all
writes are audited. Migrations create the fiscal years, the VAT accounts and tax codes, the
retained-earnings account and the default rules, so a fresh or existing database keeps posting.

## Cost tracking (light)

What it does: every stock-in may carry a `unit_cost`; each variant keeps ONE running weighted-average
cost; a sale freezes that average when the order is delivered; a report shows profit.

- **Stock-in:** `POST /api/v1/stock/receipts` lines accept optional `unit_cost` (>= 0). Only
  admin/manager/finance may send or see costs (warehouse keepers: ignored/hidden). The movement
  stores `unit_cost` and `avg_cost_after`. New average = `(units_on_hand*avg + qty*unit_cost) /
  (units_on_hand + qty)` (units on hand over all stores; stock that came in without a cost has no
  weight). Movements are append-only: to correct a cost, book a new stock-in.
- **Sales:** `OrderLine.unit_cost` is set when the order becomes `delivered` (and at once for POS
  sales) and never changes after; null = "cost unknown" (all older data). The `order.delivered`
  event payload carries `lines: [{variant_id, qty, unit_cost}]`.
- **Product page data:** `GET /api/v1/products/{id}/performance?start=&end=` (admin/manager/finance):
  per variant sold qty, revenue, avg selling price, current avg cost, profit (only over lines with a
  known cost), `cost_unknown_qty`, `stock_left`, `price_history`, `sales_by_price`; product totals;
  `cost_history` (costed stock-ins). "Sold" = delivered orders placed in the range; a returned order
  is no longer delivered, so returns drop out. Two grouped queries however many variants.
- **Report:** `profit-by-product` (`/reporting/reports/profit-by-product[/export]`): revenue, cost,
  profit, margin %.
- **Not built, on purpose:** FIFO batches, landed costs, accounting postings, stock valuation.
- **Extension points:** costing method = `apps/inventory/costing.py` only (`apply_receipt`,
  `cost_for_sale`; exposed via `inventory.contracts`). Cost is frozen in one place,
  `ordering/lifecycle._freeze_costs` (and `pos.py`), and published in `order.delivered`, so
  accounting can later post COGS from that event. More performance columns: add to
  `ordering/selectors.sales_by_variant` and `reporting/performance.py`.

## Try the API with curl

```sh
# log in (use a seeded user)
curl -s -X POST http://127.0.0.1:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"mobile":"01700000001","password":"Demo-Pass-12345"}'
# -> {"access":"...","refresh":"...","expires_in":600}

# who am I
curl -s http://127.0.0.1:8000/api/v1/me -H "Authorization: Bearer <access>"
```

| Method & path | Purpose |
|---|---|
| `GET /api/v1/health` | liveness + DB check |
| `POST /api/v1/auth/register` | create a customer (201 `{id, mobile}`) |
| `POST /api/v1/auth/login` | `{access, refresh, expires_in}` |
| `POST /api/v1/auth/refresh` | rotate the refresh token (409 `REFRESH_TOKEN_ROTATED` if another tab just did) |
| `POST /api/v1/auth/logout` | revoke the session (204) |
| `GET /api/v1/me` | current user, roles, store scope |

Errors are RFC 7807 `application/problem+json` with a stable `code` (e.g. `INVALID_CREDENTIALS`,
`UNAUTHENTICATED`, `THROTTLED`) and a `request_id`. Login and register are rate limited
(10 per minute per IP, plus per mobile); a `429 THROTTLED` just means wait a minute.

## Settings and environment

`manage.py` uses `config.settings.dev` (reads `backend/.env`). Tests use `config.settings.test`.
Production-style entry points (`config.wsgi`, `config.asgi`, `celery -A config`) default to
`config.settings.prod`.

| Variable | Needed in | Meaning |
|---|---|---|
| `DJANGO_SECRET_KEY` | all | required, no default anywhere |
| `DB_ENGINE` | optional | blank or `sqlite` = local `db.sqlite3`; `postgres` reads `DB_NAME`, `_USER`, `_PASSWORD`, `_HOST` (required) and `_PORT`, `_SSLMODE`, `_CHANNEL_BINDING` (optional) |
| `DATABASE_URL` | optional | one URL instead; wins over `DB_ENGINE`; e.g. `postgres://user:pass@127.0.0.1:55433/db` |
| `REDIS_URL` | optional | Celery broker and shared cache; unset = tasks run inside the request and the periodic (beat) tasks do not run; prod then keeps its cache in the `shared_cache` table (created by `migrate`) |
| `TRUSTED_PROXY_COUNT`, `JWT_SIGNING_KEY` | prod (required) | trusted proxies that append to `X-Forwarded-For`; the access-token signing key |
| `DJANGO_ALLOWED_HOSTS` | optional | comma separated |
| `DJANGO_SECURE_SSL_REDIRECT`, `DJANGO_TRUST_X_FORWARDED_PROTO` | prod, optional | see the root README, "Operations notes" |

On Vercel only `DJANGO_SECRET_KEY`, `DB_*` and `AWS_*` are needed. `config/settings/prod.py` works out
`DJANGO_ALLOWED_HOSTS` (from Vercel's system environment variables, which must be exposed to the
project), `TRUSTED_PROXY_COUNT`, `DJANGO_TRUST_X_FORWARDED_PROTO` and `JWT_SIGNING_KEY`; a value you
set wins. Set your own `JWT_SIGNING_KEY` before real customers use the site, and list the hosts
yourself when you have several custom domains.

## Docker: Postgres and Redis

`../docker-compose.yml` (project `retail-platform`) runs Postgres 16 on `127.0.0.1:55433` and Redis 7
on `127.0.0.1:56379` (chosen to stay clear of a local Postgres on 5432 / Redis on 6379).
`make db-up` starts both, `make db-down` stops them and deletes the data volume. The passwords below
are throwaway local-dev defaults; override with `POSTGRES_PASSWORD`, `MIGRATOR_PASSWORD`,
`APP_PASSWORD`, `AI_READER_PASSWORD` in the environment before the first `db-up`.

On first init `docker/postgres/init.sql` creates the roles:

| Role | Purpose |
|---|---|
| `migrator` | owns the `retail` database and its objects; runs `migrate` |
| `app` | runtime for web and workers: SELECT/INSERT/UPDATE/DELETE and sequence use; not owner, no DDL, no TRUNCATE (audit tables additionally lose UPDATE/DELETE) |
| `ai_reader` | read-only: SELECT on the assistant's curated `v_*` views only (text-to-SQL, off by default; see docs/ops.md) |
| `postgres` | superuser (maintenance, running the test suite) |

```sh
make db-up
# migrate as the owner
DATABASE_URL=postgres://migrator:migrator-dev-only@127.0.0.1:55433/retail make migrate
# web and workers run as the restricted role (set both URLs in .env or per command)
export DATABASE_URL=postgres://app:app-dev-only@127.0.0.1:55433/retail
export REDIS_URL=redis://127.0.0.1:56379/0
make run        # web
make worker     # Celery, queues critical + default
make beat       # Celery beat (outbox relay schedule)
```

Run the role test (`tests/test_db_roles.py`) on this compose stack. It logs in as `app` using
`TEST_APP_ROLE_PASSWORD`, so the database must already be migrated as `migrator` (above):

```sh
export TEST_APP_ROLE_PASSWORD=app-dev-only
DATABASE_URL=postgres://postgres:postgres-dev-only@127.0.0.1:55433/retail uv run pytest
```

The role test connects as `app` to that same host, port and database. It skips only when the
variable is unset, and FAILS if it is set but the login or the audit table fails. For the full
suite on a throwaway Postgres without the role test, see "Checks and tests".

## Checks and tests

```sh
make check      # everything CI runs on SQLite: ruff, import boundaries, pytest, OpenAPI snapshot
make test       # pytest only          make lint   # ruff check + format --check
make fmt        # auto-fix style       make imports  # import-linter only
make openapi    # regenerate docs/openapi.json after changing the API (then: cd ../frontend && pnpm gen:api)
```

- Tests marked `postgres` are skipped on SQLite. To run the full suite on a throwaway Postgres
  (any server where your user can create databases; pytest makes its own `test_*` database and
  migrates it), leave `TEST_APP_ROLE_PASSWORD` unset so the role test skips:
  `DATABASE_URL=postgres://user:pass@127.0.0.1:55432/retail_test uv run pytest`. (The `app` role
  is optional there: the audit migration only revokes its grants if it exists.) The role test
  needs the compose stack and `TEST_APP_ROLE_PASSWORD`; see "Docker".
- `docs/openapi.json` is committed; a test fails if it is stale (run `make openapi`).

## Layout

```
backend/
  config/            settings (base/dev/prod/test), urls, asgi/wsgi, celery app
  apps/
    kernel/          shared kernel: Money, idempotency, outbox/inbox, errors, request context
    audit/           append-only audit log (DB triggers) and entity revisions
    identity/        users, roles, staff scope, auth + refresh tokens, seed_dev_data
  tests/             pytest suite (identity, audit, kernel, api, architecture)
  docs/openapi.json  committed API schema (source of the frontend's typed client)
```

Modules may import each other **only** through `apps.<name>.contracts`; this is enforced by
import-linter (`make imports`). To add a module, follow the checklist in the root
[`README.md`](../README.md).

## Troubleshooting

- `ImproperlyConfigured: Set the DJANGO_SECRET_KEY environment variable` -> you skipped
  `cp .env.example .env`.
- Seeding says `Refusing to run` -> you are not on dev settings (`DJANGO_SETTINGS_MODULE`).
- `ImproperlyConfigured ... TRUSTED_PROXY_COUNT` when importing `config.wsgi`/`config.celery` -> those default
  to production settings; for local use `manage.py` or set
  `DJANGO_SETTINGS_MODULE=config.settings.dev`.
- Port 8000 busy -> `uv run python manage.py runserver 8001` (and set `BACKEND_URL` in the frontend).
