output "kubeconfig_path" {
  description = "Path to the local kind cluster kubeconfig."
  value       = kind_cluster.local.kubeconfig_path
}
