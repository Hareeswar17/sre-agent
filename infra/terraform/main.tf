terraform {
  required_version = ">= 1.5.0"

  required_providers {
    kind = {
      source  = "tehcyx/kind"
      version = "0.13.0"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "2.17.0"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "2.38.0"
    }
  }
}

locals {
  kubeconfig_path = abspath("${path.module}/.terraform/kubeconfig")
  namespaces      = toset(["shop", "monitoring", "agent", "envoy-gateway-system"])
}

provider "kind" {}

provider "kubernetes" {
  config_path = local.kubeconfig_path
}

provider "helm" {
  kubernetes {
    config_path = local.kubeconfig_path
  }
}

resource "kind_cluster" "local" {
  name            = "sre-agent"
  kubeconfig_path = local.kubeconfig_path
  wait_for_ready  = true

  kind_config {
    kind        = "Cluster"
    api_version = "kind.x-k8s.io/v1alpha4"

    node {
      role = "control-plane"

      extra_port_mappings {
        container_port = 80
        host_port      = 80
        protocol       = "TCP"
      }

      extra_port_mappings {
        container_port = 443
        host_port      = 443
        protocol       = "TCP"
      }
    }

    node {
      role = "worker"
    }

    node {
      role = "worker"
    }
  }
}

resource "kubernetes_namespace_v1" "platform" {
  for_each = local.namespaces

  depends_on = [kind_cluster.local]

  metadata {
    name = each.value
  }
}

resource "helm_release" "envoy_gateway" {
  name       = "eg"
  repository = "oci://docker.io/envoyproxy"
  chart      = "gateway-helm"
  version    = "v1.10.1"
  namespace  = "envoy-gateway-system"
  timeout    = 300
  wait       = true

  depends_on = [kubernetes_namespace_v1.platform]
}
