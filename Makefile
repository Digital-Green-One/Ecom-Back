.PHONY: test lint fmt run migrate openapi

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

# Regenerate the committed OpenAPI snapshot (docs/openapi.json); tests fail when it is stale.
openapi:
	uv run python manage.py export_openapi --settings=config.settings.test --file docs/openapi.json
