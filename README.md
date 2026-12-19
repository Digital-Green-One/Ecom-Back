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
uv run python manage.py seed_dev_data                      # idempotent
uv run python manage.py seed_dev_data --password 'Mine-Pass-123'   # your own password for NEW users
```

Creates 8 users, all with password `Demo-Pass-12345` unless you pass `--password`:

| Role | Mobile (any format works at login) |
|---|---|
| admin | `01700000001` |
| manager | `01700000002` |
| finance | `01700000003` |
| support | `01700000004` |
| warehouse | `01700000005` |
| cashier | `01700000006` |
| customer | `01711000001`, `01711000002` |

- Safe to re-run: users that already exist are skipped and never modified.
- Refuses to run unless `DEBUG` is on (`config.settings.dev`), so it cannot create well-known
  credentials in production.
- Today only identity data exists. Each future module adds its own seeder next to its code and
  `seed_dev_data` calls them in dependency order.

Start over from scratch: stop the server, `rm db.sqlite3`, then `migrate` and `seed_dev_data` again.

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
| `DATABASE_URL` | optional | default `sqlite:///db.sqlite3`; e.g. `postgres://user:pass@127.0.0.1:55433/db` |
| `REDIS_URL` | prod (required) | Celery broker and shared cache; unset in dev = tasks run eagerly |
| `TRUSTED_PROXY_COUNT` | prod (required) | trusted proxies that append to `X-Forwarded-For` |
| `DJANGO_ALLOWED_HOSTS` | optional | comma separated |
| `DJANGO_SECURE_SSL_REDIRECT`, `DJANGO_TRUST_X_FORWARDED_PROTO` | prod, optional | see the root README, "Operations notes" |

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
- `ImproperlyConfigured ... REDIS_URL` when importing `config.wsgi`/`config.celery` -> those default
  to production settings; for local use `manage.py` or set
  `DJANGO_SETTINGS_MODULE=config.settings.dev`.
- Port 8000 busy -> `uv run python manage.py runserver 8001` (and set `BACKEND_URL` in the frontend).
