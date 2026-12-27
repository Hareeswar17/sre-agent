# ADR 0005: Local kind cluster and staged shop installation

## Status

Accepted

## Context

The local Kubernetes environment needs a reproducible three-node kind cluster,
host mappings for ports 80 and 443, and separate `shop`, `monitoring`, and
`agent` namespaces. The shop chart uses local development images that must be
built and loaded into kind before Helm installs the chart. Terraform provider
state, cluster state, and kubeconfig credentials are local machine artifacts.

The project plan named ingress-nginx, but that project is retired. The owner
selected Gateway API with Envoy Gateway. The local kind cluster has no
LoadBalancer implementation, so a Gateway Service needs port-forwarding for
local access. Envoy Gateway v1.10 supports Kubernetes v1.34 through v1.37 per
the [upstream compatibility matrix](https://gateway.envoyproxy.io/news/releases/matrix/).

## Decision

Use the pinned kind, Kubernetes, and Helm Terraform providers to manage the
cluster and namespaces. Install Envoy Gateway v1.10.1 and its Gateway API CRDs
through the pinned Terraform Helm provider in `envoy-gateway-system`. The shop
Helm chart owns the `GatewayClass`, HTTP `Gateway`, and `HTTPRoute` that forwards
to the `shop-gateway` Service.

Keep Terraform state local and ignored by Git; commit `.terraform.lock.hcl` for
reproducible provider selection. Store the generated kubeconfig under
Terraform's ignored `.terraform` directory.

`make cluster-up` applies the kind cluster first, then applies the namespaces.
This staged bootstrap ensures the Kubernetes provider can read the kubeconfig
created by kind. Build and load the local service images before installing the
shop chart with the Helm CLI. Terraform intentionally has no shop `helm_release`.

Do not install ingress-nginx. The selected Envoy Gateway controller is installed
by Terraform, while the shop chart remains a separate Helm CLI installation
after local app images are built and loaded.

## Consequences

Terraform's first `apply` is targeted to the cluster resource; the subsequent
full apply creates the namespaces. `make cluster-down` destroys Terraform
resources, including the cluster and its workloads. The local state and
kubeconfig are not portable and must not be committed or shared.

The Gateway API route provides HTTP routing to the shop gateway. The kind node
host mappings do not expose Envoy's LoadBalancer Service directly, so local
smoke tests port-forward the generated Envoy Service. The Gateway's top-level
`Programmed` condition reports `AddressNotAssigned` without a LoadBalancer
implementation, while its listener and HTTPRoute can still be programmed.
HTTPS is not configured.
