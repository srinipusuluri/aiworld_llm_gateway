.PHONY: install test lint run console
install:
	cd apps/gateway && (uv venv && uv pip install -e ".[dev]" || (python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"))
test:
	cd apps/gateway && .venv/bin/pytest -q
lint:
	cd apps/gateway && .venv/bin/ruff check .
run:
	cd apps/gateway && .venv/bin/uvicorn gateway.main:app --reload --port 8000
console:
	cd apps/console && npm run dev

.PHONY: openapi smoke docker-build docker-up ci-local
openapi:
	cd apps/gateway && .venv/bin/python scripts/export_openapi.py
smoke:
	@test -n "$(URL)" -a -n "$(KEY)" || (echo "usage: make smoke URL=http://localhost:8000 KEY=sk-gw-..."; exit 2)
	scripts/smoke.sh $(URL) $(KEY)
docker-build:
	docker build -t llm-gateway apps/gateway
docker-up:
	docker compose up --build
ci-local: lint test
	cd apps/gateway && .venv/bin/python scripts/export_openapi.py /tmp/openapi.check.json && diff -u ../../docs/openapi.json /tmp/openapi.check.json

.PHONY: bench bench-quick
bench-venv:
	@test -d bench/.venv || (uv venv --python 3.12 bench/.venv && uv pip install --python bench/.venv/bin/python -r bench/requirements.txt)

bench: bench-venv
	bench/.venv/bin/python bench/run_all.py --full

bench-quick: bench-venv
	bench/.venv/bin/python bench/run_all.py --quick
