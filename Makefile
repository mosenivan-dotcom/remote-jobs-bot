# Recipes are plain commands so they run the same in cmd.exe (Windows) and sh (CI).
.PHONY: help install up down logs lint fmt test migrate run-bot run-workers evals

help:
	@echo install up down logs lint fmt test migrate run-bot run-workers evals

install:
	uv sync

up:
	docker compose up -d --wait

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

fmt:
	uv run ruff format .
	uv run ruff check --fix .

test:
	uv run pytest

migrate:
	uv run alembic upgrade head

run-bot:
	@echo run-bot: available from stage 1

run-workers:
	@echo run-workers: available from stage 2

evals:
	@echo evals: available from stage 1
