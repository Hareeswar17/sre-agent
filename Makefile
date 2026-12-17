PYTHON ?= python

.PHONY: test lint format up down logs smoke integration

test:
	$(PYTHON) -m pytest services/gateway/tests
	$(PYTHON) -m pytest services/orders/tests
	$(PYTHON) -m pytest services/payments/tests
	$(PYTHON) -m pytest services/inventory/tests

lint:
	ruff check services
	mypy --explicit-package-bases services/gateway/app services/orders/app services/payments/app services/inventory/app

format:
	ruff format services

up:
	docker compose up -d --build --wait

down:
	docker compose down -v

logs:
	docker compose logs -f

smoke:
	$(PYTHON) scripts/smoke.py

integration:
	$(PYTHON) -m pytest services/gateway/tests/integration -m integration -rs
	$(PYTHON) -m pytest services/orders/tests/integration -m integration -rs
	$(PYTHON) -m pytest services/payments/tests/integration -m integration -rs
	$(PYTHON) -m pytest services/inventory/tests/integration -m integration -rs
