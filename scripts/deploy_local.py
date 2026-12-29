"""Run the local kind deployment using the repository's existing Make targets."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from scripts.check_monitoring_env import (
    ERROR_MESSAGE,
    grafana_password_is_set,
    normalize_subprocess_environment,
)
from scripts.k8s_ops import (
    collect_diagnostics,
    run_command,
    run_smoke_with_port_forwards,
    wait_for_http_route,
    wait_for_rollouts,
)

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ("gateway", "orders", "payments", "inventory")
STATEFUL_COMPONENTS = ("postgres", "redis", "rabbitmq")


def _fallback_environment() -> dict[str, str]:
    """Return an environment pinned to this repository's kind kubeconfig path."""
    env = normalize_subprocess_environment(os.environ.copy())
    env["KUBECONFIG"] = str(ROOT / "infra" / "terraform" / ".terraform" / "kubeconfig")
    return env


def terraform_kubeconfig_path() -> Path:
    """Read the kubeconfig path produced by the existing Terraform outputs."""
    result = run_command(
        ["terraform", "-chdir=infra/terraform", "output", "-raw", "kubeconfig_path"],
        env=_fallback_environment(),
        capture_output=True,
    )
    path = Path(result.stdout.strip())
    return path if path.is_absolute() else (ROOT / path).resolve()


def run_make_target(make_command: str, target: str, *, env: dict[str, str]) -> None:
    """Run one existing Make target and stop immediately if it fails."""
    run_command([make_command, target], env=env)


def deploy(make_command: str) -> None:
    """Provision and deploy the local shop, then verify route and smoke flow."""
    env = _fallback_environment()
    run_make_target(make_command, "cluster-up", env=env)

    env["KUBECONFIG"] = str(terraform_kubeconfig_path())
    for target in ("images-build", "images-load", "shop-install"):
        run_make_target(make_command, target, env=env)

    resources = [f"deployment/shop-{service}" for service in SERVICES]
    resources.extend(
        f"statefulset/shop-{component}" for component in STATEFUL_COMPONENTS
    )
    wait_for_rollouts(resources, namespace="shop", env=env)
    run_command(
        [
            "kubectl",
            "wait",
            "--for=condition=Accepted",
            "--timeout=120s",
            "gatewayclass/shop",
        ],
        env=env,
    )
    wait_for_http_route(env=env)
    run_smoke_with_port_forwards(env=env)


def main() -> int:
    """Execute deployment, report failure diagnostics, and return an exit code."""
    make_command = shutil.which("make") or "make"
    env = _fallback_environment()
    if not grafana_password_is_set():
        print(ERROR_MESSAGE, file=sys.stderr)
        return 1
    try:
        deploy(make_command)
    except (OSError, RuntimeError, subprocess.SubprocessError, TimeoutError) as exc:
        print(f"Local deployment failed: {exc}", file=sys.stderr)
        try:
            kubeconfig = terraform_kubeconfig_path()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            kubeconfig = Path(env["KUBECONFIG"])
        env["KUBECONFIG"] = str(kubeconfig)
        collect_diagnostics(env=env)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
