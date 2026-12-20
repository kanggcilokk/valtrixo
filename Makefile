# Convenience targets. Backend commands run inside services/engine/.venv.
ENGINE := services/engine
WEB := apps/web
PY := $(ENGINE)/.venv/bin

.PHONY: setup migrate api worker web test lint typecheck build check

setup:
	python3 -m venv $(ENGINE)/.venv
	$(PY)/pip install -e "$(ENGINE)[dev]"
	cd $(WEB) && pnpm install

migrate:
	cd $(ENGINE) && .venv/bin/alembic upgrade head

api:
	cd $(ENGINE) && .venv/bin/uvicorn valtrixo.api.main:app_factory --factory --reload --port 8000

worker:
	cd $(ENGINE) && .venv/bin/python -m valtrixo.worker

web:
	cd $(WEB) && pnpm dev

test:
	cd $(ENGINE) && .venv/bin/pytest -q
	cd $(WEB) && pnpm test

lint:
	cd $(ENGINE) && .venv/bin/ruff check valtrixo tests && .venv/bin/ruff format --check valtrixo tests
	cd $(WEB) && pnpm lint

typecheck:
	cd $(ENGINE) && .venv/bin/mypy valtrixo
	cd $(WEB) && pnpm typecheck

build:
	cd $(WEB) && pnpm build

check: lint typecheck test build
