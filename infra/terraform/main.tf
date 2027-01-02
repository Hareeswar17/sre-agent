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

variable "grafana_admin_password" {
  description = "Grafana administrator password; stored in local Terraform state."
  type        = string
  sensitive   = true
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

resource "kubernetes_secret_v1" "grafana_admin" {
  metadata {
    name      = "kps-grafana-admin"
    namespace = "monitoring"
  }

  data = {
    "admin-user"     = "admin"
    "admin-password" = var.grafana_admin_password
  }

  type = "Opaque"

  depends_on = [kubernetes_namespace_v1.platform]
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

resource "helm_release" "kps" {
  name       = "kps"
  repository = "https://prometheus-community.github.io/helm-charts"
  chart      = "kube-prometheus-stack"
  version    = "94.6.0"
  namespace  = "monitoring"
  wait       = true
  timeout    = 900
  values     = [file("${path.module}/../../deploy/monitoring/kps-values.yaml")]

  depends_on = [kubernetes_namespace_v1.platform, kubernetes_secret_v1.grafana_admin]
}

resource "helm_release" "loki" {
  name       = "loki"
  repository = "https://grafana-community.github.io/helm-charts"
  chart      = "loki"
  version    = "22.6.0"
  namespace  = "monitoring"
  wait       = true
  timeout    = 600
  values     = [file("${path.module}/../../deploy/monitoring/loki-values.yaml")]

  depends_on = [kubernetes_namespace_v1.platform]
}

resource "kubernetes_config_map_v1" "alloy_config" {
  metadata {
    name      = "alloy-config"
    namespace = "monitoring"
  }

  data = {
    "config.alloy" = file("${path.module}/../../deploy/monitoring/alloy-config.alloy")
  }

  depends_on = [kubernetes_namespace_v1.platform]
}

resource "helm_release" "alloy" {
  name       = "alloy"
  repository = "https://grafana.github.io/helm-charts"
  chart      = "alloy"
  version    = "1.17.0"
  namespace  = "monitoring"
  wait       = true
  timeout    = 600
  values     = [file("${path.module}/../../deploy/monitoring/alloy-values.yaml")]

  depends_on = [
    kubernetes_config_map_v1.alloy_config,
    helm_release.loki,
  ]
}

resource "kubernetes_config_map_v1" "grafana_dashboard" {
  for_each = {
    for filename in fileset("${path.module}/../../deploy/monitoring/dashboards", "*.json") :
    trimsuffix(filename, ".json") => filename
  }

  metadata {
    name      = "kps-dashboard-${each.key}"
    namespace = "monitoring"
    labels = {
      grafana_dashboard = "1"
    }
  }

  data = {
    (each.value) = file("${path.module}/../../deploy/monitoring/dashboards/${each.value}")
  }

  depends_on = [kubernetes_namespace_v1.platform, helm_release.kps]
}
