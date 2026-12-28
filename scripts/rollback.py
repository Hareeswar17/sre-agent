"""Validate and demonstrate a safe rollback on an ephemeral kind cluster."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path

from scripts.k8s_ops import (
    collect_diagnostics,
    run_command,
    run_smoke_with_port_forwards,
    wait_for_http_route,
    wait_for_rollouts,
)

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ("gateway", "orders", "payments", "inventory")
SHA_PATTERN = re.compile(r"^[0-9a-fA-F]{40}$")
REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
CHART_PATH = "deploy/helm/shop"
DEV_VALUES_PATH = "deploy/helm/shop/values-dev.yaml"


class RollbackValidationError(ValueError):
    """Raised when a requested rollback is unsafe or cannot be verified."""


def validate_service(service: str) -> str:
    """Validate a service name against the four chart deployments."""
    if service not in SERVICES:
        raise RollbackValidationError(
            f"Unknown service {service!r}; choose one of: {', '.join(SERVICES)}"
        )
    return service


def validate_sha(value: str, *, field: str = "target_sha") -> str:
    """Validate and normalize a full 40-character hexadecimal Git SHA."""
    if not SHA_PATTERN.fullmatch(value):
        raise RollbackValidationError(
            f"{field} must be a full 40-character hexadecimal commit SHA"
        )
    return value.lower()


def validate_repository(repository: str) -> str:
    """Validate a GitHub owner/repository pair and normalize its case."""
    if not REPOSITORY_PATTERN.fullmatch(repository):
        raise RollbackValidationError(
            "repository must be a GitHub owner/repository pair"
        )
    return repository.lower()


def image_reference(repository: str, service: str, sha: str) -> str:
    """Build the same lowercase GHCR image name used by deploy.yml."""
    normalized_repository = validate_repository(repository)
    normalized_service = validate_service(service)
    normalized_sha = validate_sha(sha)
    return f"ghcr.io/{normalized_repository}-{normalized_service}:{normalized_sha}"


def validate_rollback_request(
    *,
    service: str,
    target_sha: str,
    baseline_sha: str,
    target_image_exists: bool,
    baseline_migrations: AbstractSet[str],
    target_migrations: AbstractSet[str],
) -> None:
    """Reject invalid targets, absent images, and schema migration downgrades."""
    validate_service(service)
    validate_sha(target_sha)
    validate_sha(baseline_sha, field="baseline_sha")
    if not target_image_exists:
        raise RollbackValidationError(
            f"Target GHCR image for {service}:{target_sha.lower()} does not exist"
        )
    missing_migrations = sorted(baseline_migrations - target_migrations)
    if missing_migrations:
        formatted = ", ".join(missing_migrations)
        raise RollbackValidationError(
            "Rollback blocked: target revision lacks Alembic migration(s) "
            f"present in the baseline: {formatted}. No database downgrade was run."
        )


def _git_output(arguments: Sequence[str]) -> str:
    """Run Git and return stdout, raising an actionable error on failure."""
    result = run_command(["git", *arguments], capture_output=True)
    return result.stdout.strip()


def _git_migrations(revision: str, service: str) -> set[str]:
    """List tracked Alembic migration paths for one service at a Git revision."""
    service = validate_service(service)
    directory = f"services/{service}/alembic/versions"
    output = _git_output(["ls-tree", "-r", "--name-only", revision, "--", directory])
    return {
        path.removeprefix(f"{directory}/")
        for path in output.splitlines()
        if path.endswith(".py")
    }


def _ensure_commit_on_main(target_sha: str) -> str:
    """Fetch main and require the target commit to be an ancestor of origin/main."""
    normalized_sha = validate_sha(target_sha)
    run_command(["git", "fetch", "origin", "main", "--no-tags"])
    commit = run_command(
        ["git", "cat-file", "-e", f"{normalized_sha}^{{commit}}"],
        capture_output=True,
        check=False,
    )
    if commit.returncode != 0:
        raise RollbackValidationError(f"Commit {normalized_sha} is not present locally")
    baseline_sha = validate_sha(
        _git_output(["rev-parse", "origin/main"]), field="baseline_sha"
    )
    ancestry = run_command(
        ["git", "merge-base", "--is-ancestor", normalized_sha, "origin/main"],
        capture_output=True,
        check=False,
    )
    if ancestry.returncode != 0:
        raise RollbackValidationError(
            f"Commit {normalized_sha} is not a commit on origin/main"
        )
    return baseline_sha


def registry_image_exists(reference: str) -> bool:
    """Check a GHCR manifest using the runner's authenticated Docker config."""
    result = run_command(
        ["docker", "buildx", "imagetools", "inspect", reference],
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def validate_repository_target(
    *,
    service: str,
    target_sha: str,
    repository: str,
) -> str:
    """Validate a main-branch target, its image, and migration compatibility."""
    service = validate_service(service)
    target_sha = validate_sha(target_sha)
    repository = validate_repository(repository)
    baseline_sha = _ensure_commit_on_main(target_sha)

    target_reference = image_reference(repository, service, target_sha)
    target_image_exists = registry_image_exists(target_reference)
    baseline_migrations = _git_migrations(baseline_sha, service)
    target_migrations = _git_migrations(target_sha, service)
    validate_rollback_request(
        service=service,
        target_sha=target_sha,
        baseline_sha=baseline_sha,
        target_image_exists=target_image_exists,
        baseline_migrations=baseline_migrations,
        target_migrations=target_migrations,
    )

    baseline_references = {
        image_reference(repository, baseline_service, baseline_sha)
        for baseline_service in SERVICES
    }
    for reference in sorted(baseline_references):
        if not registry_image_exists(reference):
            raise RollbackValidationError(
                f"Baseline GHCR image is missing; no cluster was created: {reference}"
            )
    print(
        f"Validated {service}:{target_sha}; baseline {baseline_sha}; "
        "target and baseline images exist; migration guard passed."
    )
    return baseline_sha


def check_helm_flags() -> None:
    """Confirm installed Helm supports every flag used by the rollback workflow."""
    version = run_command(
        ["helm", "version", "--short"], capture_output=True
    ).stdout.strip()
    upgrade_help = run_command(
        ["helm", "upgrade", "--help"], capture_output=True
    ).stdout
    rollback_help = run_command(
        ["helm", "rollback", "--help"], capture_output=True
    ).stdout
    required_upgrade_flags = ("--reuse-values", "--wait", "--timeout")
    required_rollback_flags = ("--wait", "--timeout")
    missing = [flag for flag in required_upgrade_flags if flag not in upgrade_help]
    missing.extend(
        flag for flag in required_rollback_flags if flag not in rollback_help
    )
    if missing:
        raise RuntimeError(
            f"Helm {version} is missing required rollback workflow flags: "
            f"{', '.join(sorted(set(missing)))}"
        )
    print(f"Helm {version} supports the required upgrade and rollback flags.")


def _helm_baseline_command(repository: str, baseline_sha: str) -> list[str]:
    """Build the baseline Helm install command with all four main image tags."""
    command = [
        "helm",
        "upgrade",
        "--install",
        "shop",
        CHART_PATH,
        "--namespace",
        "shop",
        "--values",
        DEV_VALUES_PATH,
        "--wait",
        "--timeout",
        "10m",
    ]
    for service in SERVICES:
        command.extend(
            [
                "--set-string",
                (
                    f"services.{service}.image.repository="
                    f"{image_reference(repository, service, baseline_sha).rsplit(':', 1)[0]}"
                ),
                "--set-string",
                f"services.{service}.image.tag={baseline_sha}",
            ]
        )
    command.extend(["--set-string", "imagePullSecrets[0].name=ghcr-pull"])
    return command


def _verify_service_images(
    expected_images: Mapping[str, str], *, env: Mapping[str, str]
) -> None:
    """Verify each Deployment and its ready Pods use their expected image tag."""
    for service, expected_image in expected_images.items():
        deployment_result = run_command(
            [
                "kubectl",
                "get",
                "deployment",
                f"shop-{service}",
                "--namespace",
                "shop",
                "--output",
                "json",
            ],
            env=env,
            capture_output=True,
        )
        deployment = json.loads(deployment_result.stdout)
        deployment_containers = deployment["spec"]["template"]["spec"]["containers"]
        deployment_image = next(
            container["image"]
            for container in deployment_containers
            if container.get("name") == service
        )
        if deployment_image != expected_image:
            raise RuntimeError(
                f"Deployment shop-{service} uses {deployment_image}, "
                f"expected {expected_image}"
            )

        pods_result = run_command(
            [
                "kubectl",
                "get",
                "pods",
                "--namespace",
                "shop",
                "--selector",
                f"app=shop,component={service}",
                "--output",
                "json",
            ],
            env=env,
            capture_output=True,
        )
        pods = json.loads(pods_result.stdout).get("items", [])
        ready_pods = [
            pod
            for pod in pods
            if any(
                condition.get("type") == "Ready" and condition.get("status") == "True"
                for condition in pod.get("status", {}).get("conditions", [])
            )
        ]
        if not ready_pods:
            raise RuntimeError(f"No ready Pod found for shop-{service}")
        for pod in ready_pods:
            pod_containers = pod.get("spec", {}).get("containers", [])
            pod_image = next(
                (
                    container.get("image")
                    for container in pod_containers
                    if container.get("name") == service
                ),
                None,
            )
            if pod_image != expected_image:
                pod_name = pod.get("metadata", {}).get("name", "unknown")
                raise RuntimeError(
                    f"Ready Pod {pod_name} for shop-{service} uses {pod_image}, "
                    f"expected {expected_image}"
                )


def _cluster_baseline(
    repository: str, baseline_sha: str, *, env: Mapping[str, str]
) -> None:
    """Install the current-main baseline and wait for its workloads and route."""
    run_command(_helm_baseline_command(repository, baseline_sha), env=env)
    resources = [f"deployment/shop-{service}" for service in SERVICES]
    resources.extend(
        f"statefulset/shop-{component}"
        for component in ("postgres", "redis", "rabbitmq")
    )
    wait_for_rollouts(resources, namespace="shop", env=env, timeout="600s")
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


def execute_rollback(
    *,
    service: str,
    target_sha: str,
    baseline_sha: str,
    repository: str,
    demonstrate_helm_rollback: bool,
) -> None:
    """Install baseline, upgrade one service, and optionally helm-rollback it."""
    service = validate_service(service)
    target_sha = validate_sha(target_sha)
    baseline_sha = validate_sha(baseline_sha, field="baseline_sha")
    repository = validate_repository(repository)
    current_baseline = validate_repository_target(
        service=service,
        target_sha=target_sha,
        repository=repository,
    )
    if current_baseline != baseline_sha:
        raise RollbackValidationError(
            "origin/main changed after preflight; rerun the workflow so baseline "
            "images and migration checks match the new main revision"
        )

    env = os.environ.copy()
    _cluster_baseline(repository, baseline_sha, env=env)
    baseline_images = {
        name: image_reference(repository, name, baseline_sha) for name in SERVICES
    }
    _verify_service_images(baseline_images, env=env)
    run_smoke_with_port_forwards(env=env)

    target_image = image_reference(repository, service, target_sha)
    run_command(
        [
            "helm",
            "upgrade",
            "shop",
            CHART_PATH,
            "--namespace",
            "shop",
            "--reuse-values",
            "--set-string",
            f"services.{service}.image.repository={target_image.rsplit(':', 1)[0]}",
            "--set-string",
            f"services.{service}.image.tag={target_sha}",
            "--wait",
            "--timeout",
            "10m",
        ],
        env=env,
    )
    wait_for_rollouts(
        [f"deployment/shop-{service}"], namespace="shop", env=env, timeout="600s"
    )
    target_images = dict(baseline_images)
    target_images[service] = target_image
    _verify_service_images(target_images, env=env)
    print(
        f"Verified {service} runs {target_sha}; the other three services "
        "still use the baseline image."
    )
    run_smoke_with_port_forwards(env=env)

    if demonstrate_helm_rollback:
        run_command(
            [
                "helm",
                "rollback",
                "shop",
                "0",
                "--namespace",
                "shop",
                "--wait",
                "--timeout",
                "10m",
            ],
            env=env,
        )
        wait_for_rollouts(
            [f"deployment/shop-{name}" for name in SERVICES],
            namespace="shop",
            env=env,
            timeout="600s",
        )
        _verify_service_images(baseline_images, env=env)
        run_smoke_with_port_forwards(env=env)
        print("Helm rollback to the previous release revision and smoke test passed.")


def _write_github_output(name: str, value: str) -> None:
    """Append a validated output value to GitHub Actions output when available."""
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as output_file:
            output_file.write(f"{name}={value}\n")
    else:
        print(f"{name}={value}")


def _parse_bool(value: str) -> bool:
    """Parse a strict true/false command-line value."""
    normalized = value.strip().lower()
    if normalized not in {"true", "false"}:
        raise argparse.ArgumentTypeError("expected 'true' or 'false'")
    return normalized == "true"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("check-helm", help="check required installed Helm flags")

    validate_parser = subparsers.add_parser(
        "validate", help="preflight a rollback target"
    )
    validate_parser.add_argument("--service", required=True)
    validate_parser.add_argument("--target-sha", required=True)
    validate_parser.add_argument("--repository", required=True)

    execute_parser = subparsers.add_parser(
        "execute", help="run the ephemeral rollback demo"
    )
    execute_parser.add_argument("--service", required=True)
    execute_parser.add_argument("--target-sha", required=True)
    execute_parser.add_argument("--baseline-sha", required=True)
    execute_parser.add_argument("--repository", required=True)
    execute_parser.add_argument(
        "--demonstrate-helm-rollback", type=_parse_bool, required=True
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run validation or rollback workflow logic and return a process exit code."""
    args = _parser().parse_args(argv)
    try:
        if args.command == "check-helm":
            check_helm_flags()
            return 0
        if args.command == "validate":
            baseline_sha = validate_repository_target(
                service=args.service,
                target_sha=args.target_sha,
                repository=args.repository,
            )
            _write_github_output("baseline_sha", baseline_sha)
            return 0
        execute_rollback(
            service=args.service,
            target_sha=args.target_sha,
            baseline_sha=args.baseline_sha,
            repository=args.repository,
            demonstrate_helm_rollback=args.demonstrate_helm_rollback,
        )
    except (OSError, RuntimeError, subprocess.SubprocessError, TimeoutError) as exc:
        print(f"Rollback workflow failed: {exc}", file=sys.stderr)
        if args.command == "execute":
            collect_diagnostics(env=os.environ.copy())
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
