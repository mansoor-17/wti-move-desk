.PHONY: up down test lint fmt check gate gateway-setup gateway-up

up:
	docker compose up -d --wait

down:
	docker compose --profile gateway down

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .

check: lint test

# Leak tests. Unlike `make test`, a missing database is a failure, not a skip.
gate:
	REQUIRE_DB=1 uv run pytest -m gate

# Once: makes the run-token keys and the gateway's password, writes them to .env, prints none.
gateway-setup:
	uv run python -m gateway.setup

gateway-up:
	docker compose --profile gateway up -d --build --wait gateway
