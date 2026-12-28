PYTHON ?= python

.PHONY: test lint format up down logs smoke integration helm-lint helm-template cluster-up cluster-down images-build images-load shop-install deploy

HELM ?= helm
TERRAFORM ?= terraform
KIND ?= kind
DOCKER ?= docker
SHOP_HELM_CHART = deploy/helm/shop
SHOP_HELM_DEV_VALUES = $(SHOP_HELM_CHART)/values-dev.yaml
KIND_CLUSTER = sre-agent

test:
	$(PYTHON) -m pytest services/gateway/tests
	$(PYTHON) -m pytest services/orders/tests
	$(PYTHON) -m pytest services/payments/tests
	$(PYTHON) -m pytest services/inventory/tests
	$(PYTHON) -m pytest scripts/tests

lint:
	ruff check services scripts
	mypy --explicit-package-bases services/gateway/app services/orders/app services/payments/app services/inventory/app scripts

format:
	ruff format services scripts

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

helm-lint:
	$(HELM) lint $(SHOP_HELM_CHART) -f $(SHOP_HELM_DEV_VALUES)

helm-template:
	$(HELM) template shop $(SHOP_HELM_CHART) -f $(SHOP_HELM_DEV_VALUES)

cluster-up:
	$(TERRAFORM) -chdir=infra/terraform init -lockfile=readonly
	$(TERRAFORM) -chdir=infra/terraform apply -target=kind_cluster.local -auto-approve
	$(TERRAFORM) -chdir=infra/terraform apply -auto-approve

cluster-down:
	$(TERRAFORM) -chdir=infra/terraform destroy -auto-approve

images-build:
	$(DOCKER) build --tag sre-agent/gateway:dev services/gateway
	$(DOCKER) build --tag sre-agent/orders:dev services/orders
	$(DOCKER) build --tag sre-agent/payments:dev services/payments
	$(DOCKER) build --tag sre-agent/inventory:dev services/inventory

images-load:
	$(KIND) load docker-image --name $(KIND_CLUSTER) sre-agent/gateway:dev sre-agent/orders:dev sre-agent/payments:dev sre-agent/inventory:dev

shop-install:
	$(HELM) upgrade --install shop $(SHOP_HELM_CHART) --namespace shop --values $(SHOP_HELM_DEV_VALUES) --wait --timeout 5m

deploy:
	$(PYTHON) -m scripts.deploy_local
