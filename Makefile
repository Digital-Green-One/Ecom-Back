.PHONY: test lint fmt run migrate openapi imports check startapp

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
