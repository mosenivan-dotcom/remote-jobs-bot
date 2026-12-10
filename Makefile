# Recipes are plain commands so they run the same in cmd.exe (Windows) and sh (CI).
.PHONY: help install up down logs lint fmt test migrate run-bot run-workers collect process vacancies tg-login evals

help:
	@echo install up down logs lint fmt test migrate run-bot run-workers collect process vacancies tg-login evals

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
	uv run python -m app.bot

run-workers:
	uv run arq app.workers.WorkerSettings

# One-off runs of the worker jobs.
collect:
	uv run python -m app.workers collect

process:
	uv run python -m app.workers process

vacancies:
	uv run python -m app.workers stats

# One-time login of the collector's Telegram account (phone and code typed by the owner).
tg-login:
	uv run python -m app.collectors.telegram_login

evals:
	uv run python -m evals.run
