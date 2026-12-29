# Shop Helm chart

The chart installs the four HTTP services, plus single-replica PostgreSQL,
Redis, and RabbitMQ StatefulSets. The stateful components each request a
persistent volume; set their `stateful.<component>.persistence.storageClassName`
values when the cluster does not provide a default storage class.

Build the service images before installing. Each app image can be configured
independently with `services.<name>.image.repository` and
`services.<name>.image.tag`. Set the chart-level `imagePullSecrets` list when
images require registry authentication. Use `values-dev.yaml` only for local
development; its credentials are development-only and must not be used in a
shared or production cluster. For non-development use, provide credentials
through a protected values source and do not commit them. Credentials used in
generated connection URLs must be URI-safe.

The Compose host mappings are host ports 8080 (gateway) and 8004 (inventory),
while both containers listen on port 8000. In Kubernetes, all app Services
listen on 8000 and target the container's 8000 port. For local access, run
each command in a separate PowerShell terminal:

```powershell
kubectl --kubeconfig=infra/terraform/.terraform/kubeconfig port-forward --namespace shop service/shop-gateway 8080:8000
kubectl --kubeconfig=infra/terraform/.terraform/kubeconfig port-forward --namespace shop service/shop-inventory 8004:8000
```

ServiceMonitor resources for the four HTTP services and RabbitMQ are opt-in:
`monitoring.enabled` defaults to `false` so CI and rollback can install the
chart without Prometheus Operator CRDs. The local `make shop-install` target
passes `deploy/monitoring/shop-monitoring-values.yaml` after Terraform installs
the monitoring stack. RabbitMQ's enabled `rabbitmq_prometheus` plugin exposes
detailed queue metrics through the Service's named `metrics` port (15692).

The default app replica count is one. Do not increase it until migrations and
outbox publishing are coordinated across replicas; see
`docs/adr/0004-single-replica-helm-chart.md`.
Orders, Payments, and Inventory use the `Recreate` upgrade strategy to avoid
old/new pod overlap, so upgrades to these services incur downtime while the
replacement pod starts and becomes ready.

When Envoy Gateway is installed, this chart creates a GatewayClass, an HTTP
Gateway on port 80, and an HTTPRoute to the `shop-gateway` Service. The local
kind cluster does not include a LoadBalancer implementation, so use
port-forwarding to access the generated Envoy Service. Check that the route is
accepted and its backend references resolve, then select and forward the
generated Service:

```powershell
kubectl --kubeconfig=infra/terraform/.terraform/kubeconfig get httproute shop-gateway -n shop -o yaml
$env:ENVOY_SERVICE = kubectl --kubeconfig=infra/terraform/.terraform/kubeconfig get service -n envoy-gateway-system -l 'gateway.envoyproxy.io/owning-gateway-namespace=shop,gateway.envoyproxy.io/owning-gateway-name=shop' -o jsonpath='{.items[0].metadata.name}'
kubectl --kubeconfig=infra/terraform/.terraform/kubeconfig port-forward -n envoy-gateway-system "service/$($env:ENVOY_SERVICE)" 8080:80
```

Confirm the HTTPRoute's `Accepted` and `ResolvedRefs` conditions are `True` in
the YAML output.

The Gateway's top-level `Programmed` condition remains false with
`AddressNotAssigned` because kind does not provide an external LoadBalancer
address. The listener and HTTPRoute can still be programmed and tested through
the generated Service.

From the repository root, run `make helm-lint` and `make helm-template` to
validate the chart using `values-dev.yaml`.
