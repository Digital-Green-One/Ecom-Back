.PHONY: test lint fmt run migrate openapi imports check startapp db-up db-down worker beat

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .

migrate:
	uv run python manage.py migrate

run:
	uv run python manage.py runserver

# Local Postgres 16 (127.0.0.1:55433) + Redis 7 (127.0.0.1:56379); see ../docker-compose.yml.
# Roles are created on first init only: `make db-down` removes the volumes so the next db-up re-inits.
db-up:
	docker compose -p retail-platform -f ../docker-compose.yml up -d --wait

db-down:
	docker compose -p retail-platform -f ../docker-compose.yml down -v

# Celery worker / beat against the compose Redis (needs REDIS_URL, e.g. redis://127.0.0.1:56379/0,
# and DATABASE_URL as the `app` role). Without DJANGO_SETTINGS_MODULE, celery -A config uses prod.
worker:
	DJANGO_SETTINGS_MODULE=config.settings.dev uv run celery -A config worker -Q critical,default,notifications -l info

beat:
	DJANGO_SETTINGS_MODULE=config.settings.dev uv run celery -A config beat -l info

# Scaffold a module under apps/: make startapp name=<n>
startapp:
	uv run python manage.py startapp $(name)

# Regenerate the committed OpenAPI snapshot (docs/openapi.json); tests fail when it is stale.
openapi:
	uv run python manage.py export_openapi --settings=config.settings.test --file docs/openapi.json

# Architecture boundaries (.importlinter); also exercised by tests/architecture/test_boundaries.py.
imports:
	uv run lint-imports

# Everything CI runs on SQLite: style, import boundaries, tests (incl. the OpenAPI snapshot test),
# then regenerate the snapshot and fail if that changes the committed file.
check: lint imports test
	$(MAKE) openapi
	git diff --exit-code -- docs/openapi.json
