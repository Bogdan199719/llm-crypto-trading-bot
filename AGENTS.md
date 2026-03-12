# Repository Guidelines

## Project Structure & Module Organization
Application code lives under `app/`. Keep HTTP endpoints in `app/api/endpoints/`, web routes in `app/web/`, Jinja templates in `app/templates/`, Telegram handlers in `app/telegram/`, and core trading logic in `app/services/`. Use `app/pipeline/` for orchestration, `app/scheduler/` for APScheduler jobs, `app/models/` for SQLAlchemy models, and `app/schemas/` for API contracts. Static assets are in `app/static/`, migrations in `alembic/versions/`, tests in `tests/`, and design notes in `docs/`.

## Build, Test, and Development Commands
- `./install.sh` bootstraps `.env` and starts the Docker stack.
- `docker compose up -d --build` rebuilds and runs the local FastAPI, Postgres, and Redis services.
- `uvicorn app.main:app --reload --host 0.0.0.0 --port 8000` runs the app outside Docker.
- `alembic upgrade head` applies all schema migrations.
- `pytest -q tests` runs the full test suite.
- `ruff check .` enforces linting and import ordering.
- `mypy app` checks typed application code.

## Coding Style & Naming Conventions
Target Python 3.12. Use 4-space indentation and keep lines at or under 100 characters as configured in `pyproject.toml`. Follow `snake_case` for modules, functions, and variables, `PascalCase` for classes, and `UPPER_SNAKE_CASE` for environment variables. Keep route handlers thin; move exchange, risk, and decision logic into `app/services/`. Add or preserve type hints in touched files.

## Testing Guidelines
Tests use `pytest` with async support enabled in `pytest.ini`. Name files `test_*.py` and mirror the unit under test, for example `tests/test_execution_engine.py`. Reuse shared fixtures from `tests/conftest.py`. Mock external systems such as Bybit, Redis, Telegram, and LLM providers so tests stay deterministic. Changes to trading rules, auth, schedulers, or migrations should ship with updated tests.

## Commit & Pull Request Guidelines
This checkout does not include `.git`, so commit history could not be inspected directly. Use short, imperative commit subjects such as `Add diagnostics coverage for review actions`. Keep each commit focused on one change. PRs should include a summary, linked issue when available, test results, migration notes for Alembic changes, and screenshots for UI updates under `app/web/` or `app/templates/`.

## Security & Configuration Tips
Store secrets only in `.env`; never commit API keys, admin credentials, or live exchange settings. Prefer `BYBIT_TESTNET=true` and non-live trading modes during development. Review `.env.example` before enabling live execution, especially authentication, leverage, and risk-limit settings.
