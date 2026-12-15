.PHONY: test lint fmt run migrate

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
