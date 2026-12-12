.PHONY: test lint format

test:
	python -m pytest services/gateway/tests
	python -m pytest services/orders/tests
	python -m pytest services/payments/tests
	python -m pytest services/inventory/tests

lint:
	ruff check services
	mypy --explicit-package-bases services/gateway/app services/orders/app services/payments/app services/inventory/app

format:
	ruff format services
