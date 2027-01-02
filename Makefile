PYTHON ?= python

.PHONY: test lint format up down logs smoke integration helm-lint helm-template cluster-up cluster-down images-build images-load shop-install deploy check-grafana-admin-password load verify-logs verify-monitoring grafana prometheus

HELM ?= helm
TERRAFORM ?= terraform
KIND ?= kind
DOCKER ?= docker
SHOP_HELM_CHART = deploy/helm/shop
SHOP_HELM_DEV_VALUES = $(SHOP_HELM_CHART)/values-dev.yaml
KIND_CLUSTER = sre-agent
LOAD_RPS ?= 1
LOAD_DURATION ?= 300
LOAD_CONCURRENCY ?= 5
LOAD_SKU ?= day9-load-widget
LOAD_READ_RATIO ?= 0.5
LOAD_SEED ?= 1
GATEWAY_URL ?= http://localhost:8080
INVENTORY_URL ?= http://localhost:8004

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

check-grafana-admin-password:
	$(PYTHON) scripts/check_monitoring_env.py

cluster-up: check-grafana-admin-password
	$(TERRAFORM) -chdir=infra/terraform init -lockfile=readonly
	$(TERRAFORM) -chdir=infra/terraform apply -target=kind_cluster.local -auto-approve
	$(TERRAFORM) -chdir=infra/terraform apply -auto-approve

cluster-down: check-grafana-admin-password
	$(TERRAFORM) -chdir=infra/terraform destroy -auto-approve

images-build:
	$(DOCKER) build --tag sre-agent/gateway:dev services/gateway
	$(DOCKER) build --tag sre-agent/orders:dev services/orders
	$(DOCKER) build --tag sre-agent/payments:dev services/payments
	$(DOCKER) build --tag sre-agent/inventory:dev services/inventory

images-load:
	$(KIND) load docker-image --name $(KIND_CLUSTER) sre-agent/gateway:dev sre-agent/orders:dev sre-agent/payments:dev sre-agent/inventory:dev

shop-install:
	$(HELM) upgrade --install shop $(SHOP_HELM_CHART) --namespace shop --values $(SHOP_HELM_DEV_VALUES) --values deploy/monitoring/shop-monitoring-values.yaml --wait --timeout 5m

load:
	$(PYTHON) scripts/load.py --rps $(LOAD_RPS) --duration $(LOAD_DURATION) --concurrency $(LOAD_CONCURRENCY) --sku $(LOAD_SKU) --read-ratio $(LOAD_READ_RATIO) --seed $(LOAD_SEED) --gateway-url $(GATEWAY_URL) --inventory-url $(INVENTORY_URL)

verify-logs:
	$(PYTHON) -m scripts.verify_logs

verify-monitoring:
	$(PYTHON) scripts/verify_monitoring.py

grafana:
	kubectl --kubeconfig=infra/terraform/.terraform/kubeconfig --namespace monitoring port-forward service/kps-grafana 3000:80

prometheus:
	kubectl --kubeconfig=infra/terraform/.terraform/kubeconfig --namespace monitoring port-forward service/kps-prometheus 9090:9090

deploy:
	$(PYTHON) -m scripts.deploy_local
