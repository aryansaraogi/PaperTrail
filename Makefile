# Recipes stick to plain commands so they run under both sh and Windows cmd.
N ?= 200

# honcho relays Vite's output, which the Windows default code page cannot encode.
export PYTHONUTF8 = 1

.PHONY: install db migrate dev test lint format seed eval

install:
	uv sync
	npm --prefix web install

db:
	docker compose up -d --wait postgres

migrate: db
	uv run alembic upgrade head

dev: migrate
	uv run honcho start

test: db
	uv run pytest
	npm --prefix web run test

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	npm --prefix web run lint
	npm --prefix web run typecheck

format:
	uv run ruff check --fix .
	uv run ruff format .
	npm --prefix web run format

seed: migrate
	uv run python -m eval.seed

eval: db
	uv run python -m eval.run_eval --n $(N)
