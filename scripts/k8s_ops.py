"""Bounded Kubernetes readiness, smoke-test, and diagnostic helpers."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
ENVOY_SERVICE_SELECTOR = (
    "gateway.envoyproxy.io/owning-gateway-namespace=shop,"
    "gateway.envoyproxy.io/owning-gateway-name=shop"
)
ENVOY_CONTROLLER = "gateway.envoyproxy.io/gatewayclass-controller"
SENSITIVE_VALUE_PATTERN = re.compile(
    r"""(?i)(password|passwd|pass|token|secret|api[_-]?key|authorization)"""
    r"""[\"']?(\s*[:=]\s*[\"']?)([^,\s\"'}]+)"""
)
URL_CREDENTIAL_PATTERN = re.compile(r"""(?i)([a-z][a-z0-9+.-]*://)[^/\s@]+@""")


def redact_sensitive_text(text: str) -> str:
    """Redact known development credentials, credential URLs, and secret fields."""
    redacted = text.replace("sre_agent_dev_only", "[REDACTED]")
    redacted = URL_CREDENTIAL_PATTERN.sub(r"\1[REDACTED]@", redacted)
    return SENSITIVE_VALUE_PATTERN.sub(r"\1\2[REDACTED]", redacted)


class CommandError(RuntimeError):
    """Raised when a required subprocess exits unsuccessfully."""

    def __init__(self, command: Sequence[str], returncode: int) -> None:
        rendered = subprocess.list2cmdline(list(command))
        super().__init__(f"Command failed with exit code {returncode}: {rendered}")
        self.command = tuple(command)
        self.returncode = returncode


def run_command(
    command: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    capture_output: bool = False,
    check: bool = True,
    announce: bool = True,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command without a shell and optionally enforce success."""
    if announce:
        print(f"+ {subprocess.list2cmdline(list(command))}", flush=True)
    result = subprocess.run(
        list(command),
        cwd=ROOT,
        env=dict(env) if env is not None else None,
        text=True,
        capture_output=capture_output,
        check=False,
        timeout=timeout,
    )
    if result.returncode != 0 and check:
        if result.stdout:
            print(result.stdout, end="")
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)
        raise CommandError(command, result.returncode)
    return result


def route_is_ready(route: Mapping[str, Any]) -> bool:
    """Return whether shop's HTTPRoute is accepted and its references resolve."""
    status = route.get("status", {})
    if not isinstance(status, Mapping):
        return False
    parents = status.get("parents", [])
    if not isinstance(parents, list):
        return False
    for parent in parents:
        if not isinstance(parent, Mapping):
            continue
        parent_ref = parent.get("parentRef", {})
        if not isinstance(parent_ref, Mapping):
            continue
        conditions = parent.get("conditions", [])
        if not isinstance(conditions, list):
            continue
        condition_status = {
            condition.get("type"): condition.get("status")
            for condition in conditions
            if isinstance(condition, Mapping)
        }
        if (
            parent_ref.get("name") == "shop"
            and parent_ref.get("sectionName") == "http"
            and parent.get("controllerName") == ENVOY_CONTROLLER
            and condition_status.get("Accepted") == "True"
            and condition_status.get("ResolvedRefs") == "True"
        ):
            return True
    return False


def wait_for_http_route(
    *,
    env: Mapping[str, str],
    timeout_seconds: float = 120.0,
    poll_interval_seconds: float = 2.0,
) -> None:
    """Poll the shop HTTPRoute until Accepted and ResolvedRefs are both true."""
    deadline = time.monotonic() + timeout_seconds
    last_status = "no status received"
    command = [
        "kubectl",
        "get",
        "httproute",
        "shop-gateway",
        "--namespace",
        "shop",
        "--output",
        "json",
    ]
    while True:
        result = run_command(
            command,
            env=env,
            capture_output=True,
            check=False,
            announce=False,
        )
        if result.returncode == 0:
            try:
                route = json.loads(result.stdout)
            except json.JSONDecodeError as exc:
                last_status = f"invalid route JSON: {exc}"
            else:
                if route_is_ready(route):
                    print("HTTPRoute shop-gateway is Accepted with ResolvedRefs=True.")
                    return
                last_status = json.dumps(route.get("status", {}), sort_keys=True)
        else:
            last_status = result.stderr.strip() or result.stdout.strip()
        if time.monotonic() >= deadline:
            raise TimeoutError(
                "HTTPRoute shop-gateway did not become Accepted with "
                f"ResolvedRefs=True within {timeout_seconds:g}s: {last_status}"
            )
        time.sleep(min(poll_interval_seconds, max(0.0, deadline - time.monotonic())))


def find_envoy_service(
    *,
    env: Mapping[str, str],
    timeout_seconds: float = 120.0,
    poll_interval_seconds: float = 2.0,
) -> str:
    """Wait for and return the Envoy data-plane Service selected by chart labels."""
    deadline = time.monotonic() + timeout_seconds
    last_status = "no matching Service"
    command = [
        "kubectl",
        "get",
        "services",
        "--namespace",
        "envoy-gateway-system",
        "--selector",
        ENVOY_SERVICE_SELECTOR,
        "--output",
        "json",
    ]
    while True:
        result = run_command(
            command,
            env=env,
            capture_output=True,
            check=False,
            announce=False,
        )
        if result.returncode == 0:
            try:
                items = json.loads(result.stdout)["items"]
                service_name = items[0]["metadata"]["name"]
            except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
                last_status = str(exc)
            else:
                if isinstance(service_name, str) and service_name:
                    return service_name
                last_status = "matching Service has no metadata.name"
        else:
            last_status = result.stderr.strip() or result.stdout.strip()
        if time.monotonic() >= deadline:
            raise TimeoutError(
                "No Envoy data-plane Service matched the chart's ownership labels "
                f"within {timeout_seconds:g}s: {last_status}"
            )
        time.sleep(min(poll_interval_seconds, max(0.0, deadline - time.monotonic())))


def wait_for_rollouts(
    resources: Sequence[str],
    *,
    namespace: str,
    env: Mapping[str, str],
    timeout: str = "180s",
) -> None:
    """Wait for each named Deployment or StatefulSet rollout to complete."""
    for resource in resources:
        run_command(
            [
                "kubectl",
                "rollout",
                "status",
                resource,
                "--namespace",
                namespace,
                f"--timeout={timeout}",
            ],
            env=env,
        )


def _wait_for_ready_urls(
    urls: Sequence[str],
    forwards: Sequence[subprocess.Popen[str]],
    logs: Sequence[Path],
    *,
    timeout_seconds: float,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_results = {url: "not checked" for url in urls}
    while True:
        for process, log_path in zip(forwards, logs, strict=True):
            if process.poll() is not None:
                raise RuntimeError(
                    f"kubectl port-forward exited with {process.returncode}: "
                    f"{log_path.read_text(encoding='utf-8', errors='replace')}"
                )
        all_ready = True
        for url in urls:
            try:
                with urlopen(url, timeout=2.0) as response:
                    if 200 <= response.status < 300:
                        last_results[url] = f"HTTP {response.status}"
                    else:
                        all_ready = False
                        last_results[url] = f"HTTP {response.status}"
            except (HTTPError, URLError, OSError) as exc:
                all_ready = False
                last_results[url] = str(exc)
        if all_ready:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Port-forwarded readiness checks timed out: {last_results}"
            )
        time.sleep(0.5)


def _stop_process(process: subprocess.Popen[str]) -> None:
    """Terminate a port-forward process, escalating to kill if needed."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5.0)


def run_with_port_forwards(
    forwarding_specs: Sequence[tuple[str, str, str, str]],
    *,
    env: Mapping[str, str],
    action: Callable[[], None],
    readiness_timeout_seconds: float = 60.0,
) -> None:
    """Start port-forwards, wait for readiness, run an action, and always clean up."""
    if not forwarding_specs:
        raise ValueError("at least one port-forward specification is required")
    with tempfile.TemporaryDirectory(prefix="sre-agent-port-forward-") as temp_dir:
        forwards: list[subprocess.Popen[str]] = []
        streams: list[TextIO] = []
        log_paths: list[Path] = []
        try:
            for index, (namespace, resource, ports, _) in enumerate(forwarding_specs):
                log_path = Path(temp_dir) / f"port-forward-{index}.log"
                stream = log_path.open("w", encoding="utf-8")
                try:
                    process = subprocess.Popen(
                        [
                            "kubectl",
                            "port-forward",
                            "--address",
                            "127.0.0.1",
                            "--namespace",
                            namespace,
                            resource,
                            ports,
                        ],
                        cwd=ROOT,
                        env=dict(env),
                        stdout=stream,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                except OSError:
                    stream.close()
                    raise
                streams.append(stream)
                forwards.append(process)
                log_paths.append(log_path)
            _wait_for_ready_urls(
                [spec[3] for spec in forwarding_specs],
                forwards,
                log_paths,
                timeout_seconds=readiness_timeout_seconds,
            )
            action()
        finally:
            for process in reversed(forwards):
                _stop_process(process)
            for open_stream in streams:
                open_stream.close()


def run_smoke_with_port_forwards(
    *,
    env: Mapping[str, str],
    python_executable: str = sys.executable,
    readiness_timeout_seconds: float = 60.0,
) -> None:
    """Forward Envoy and Inventory, wait for readiness, run smoke, and clean up."""
    envoy_service = find_envoy_service(env=env)
    forwarding_specs = (
        (
            "envoy-gateway-system",
            f"service/{envoy_service}",
            "8080:80",
            "http://127.0.0.1:8080/readyz",
        ),
        (
            "shop",
            "service/shop-inventory",
            "8004:8000",
            "http://127.0.0.1:8004/readyz",
        ),
    )

    def run_smoke() -> None:
        run_command([python_executable, "scripts/smoke.py"], env=env)

    run_with_port_forwards(
        forwarding_specs,
        env=env,
        action=run_smoke,
        readiness_timeout_seconds=readiness_timeout_seconds,
    )


DIAGNOSTIC_TIMEOUT_SECONDS = 30.0
DIAGNOSTIC_TOTAL_TIMEOUT_SECONDS = 120.0
DIAGNOSTIC_LOG_TAIL_LINES = 100


def _run_diagnostic_command(
    command: Sequence[str], *, env: Mapping[str, str], deadline: float
) -> subprocess.CompletedProcess[str] | None:
    """Run one diagnostic command within both command and collection deadlines."""
    remaining_seconds = deadline - time.monotonic()
    if remaining_seconds <= 0:
        print(
            "Skipping diagnostic command; the overall diagnostics deadline "
            "was reached.",
            file=sys.stderr,
        )
        return None
    command_timeout = min(DIAGNOSTIC_TIMEOUT_SECONDS, remaining_seconds)
    try:
        return run_command(
            command,
            env=env,
            capture_output=True,
            check=False,
            timeout=command_timeout,
        )
    except subprocess.TimeoutExpired:
        print(
            f"Diagnostic command timed out after {command_timeout:g}s: "
            f"{subprocess.list2cmdline(list(command))}",
            file=sys.stderr,
        )
        return None


def collect_diagnostics(*, env: Mapping[str, str]) -> None:
    """Print pod status, events, Gateway API resources, and bounded pod logs."""
    deadline = time.monotonic() + DIAGNOSTIC_TOTAL_TIMEOUT_SECONDS
    print("\n===== Kubernetes diagnostics =====", file=sys.stderr, flush=True)
    commands = (
        ["kubectl", "get", "pods", "--all-namespaces", "--output", "wide"],
        [
            "kubectl",
            "get",
            "events",
            "--all-namespaces",
            "--sort-by=.metadata.creationTimestamp",
        ],
        ["kubectl", "get", "gatewayclass", "--output", "yaml"],
        [
            "kubectl",
            "get",
            "gateways,httproutes",
            "--all-namespaces",
            "--output",
            "yaml",
        ],
    )
    for command in commands:
        print(f"\n$ {subprocess.list2cmdline(command)}", file=sys.stderr)
        result = _run_diagnostic_command(command, env=env, deadline=deadline)
        if result is not None:
            print(
                redact_sensitive_text(result.stdout or result.stderr or "(no output)"),
                file=sys.stderr,
            )

    pods_result = _run_diagnostic_command(
        ["kubectl", "get", "pods", "--all-namespaces", "--output", "json"],
        env=env,
        deadline=deadline,
    )
    if pods_result is None or pods_result.returncode != 0:
        return
    try:
        pods = json.loads(pods_result.stdout).get("items", [])
    except json.JSONDecodeError:
        print("Could not parse pod list for log collection.", file=sys.stderr)
        return
    for pod in pods:
        metadata = pod.get("metadata", {})
        namespace = metadata.get("namespace")
        name = metadata.get("name")
        if not namespace or not name:
            continue
        for extra_args in ([], ["--previous"]):
            command = [
                "kubectl",
                "logs",
                "--namespace",
                namespace,
                name,
                "--all-containers=true",
                "--prefix=true",
                f"--tail={DIAGNOSTIC_LOG_TAIL_LINES}",
                *extra_args,
            ]
            print(f"\n$ {subprocess.list2cmdline(command)}", file=sys.stderr)
            result = _run_diagnostic_command(command, env=env, deadline=deadline)
            if result is not None:
                print(
                    redact_sensitive_text(
                        result.stdout or result.stderr or "(no output)"
                    ),
                    file=sys.stderr,
                )
