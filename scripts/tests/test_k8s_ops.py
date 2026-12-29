from __future__ import annotations

import subprocess
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import k8s_ops


def _ready_route() -> dict[str, Any]:
    return {
        "status": {
            "parents": [
                {
                    "parentRef": {"name": "shop", "sectionName": "http"},
                    "controllerName": "gateway.envoyproxy.io/gatewayclass-controller",
                    "conditions": [
                        {"type": "Accepted", "status": "True"},
                        {"type": "ResolvedRefs", "status": "True"},
                    ],
                }
            ]
        }
    }


def test_route_is_ready_only_for_accepted_resolved_shop_parent() -> None:
    route = _ready_route()

    assert k8s_ops.route_is_ready(route)

    route["status"]["parents"][0]["conditions"][1]["status"] = "False"
    assert not k8s_ops.route_is_ready(route)


def test_route_is_not_ready_for_another_gateway_or_controller() -> None:
    route: Mapping[str, Any] = {
        "status": {
            "parents": [
                {
                    "parentRef": {"name": "other", "sectionName": "http"},
                    "controllerName": "gateway.envoyproxy.io/gatewayclass-controller",
                    "conditions": [
                        {"type": "Accepted", "status": "True"},
                        {"type": "ResolvedRefs", "status": "True"},
                    ],
                }
            ]
        }
    }

    assert not k8s_ops.route_is_ready(route)


def test_wait_for_rollouts_checks_each_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr(
        k8s_ops,
        "run_command",
        lambda command, **kwargs: commands.append(list(command)),
    )

    k8s_ops.wait_for_rollouts(
        ["deployment/shop-gateway", "statefulset/shop-postgres"],
        namespace="shop",
        env={"KUBECONFIG": "test-kubeconfig"},
    )

    assert len(commands) == 2
    assert commands[0][3] == "deployment/shop-gateway"
    assert commands[1][3] == "statefulset/shop-postgres"
    assert all("--timeout=180s" in command for command in commands)


def test_find_envoy_service_waits_for_matching_owned_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    results = iter(
        [
            SimpleNamespace(returncode=0, stdout='{"items": []}', stderr=""),
            SimpleNamespace(
                returncode=0,
                stdout='{"items": [{"metadata": {"name": "envoy-shop"}}]}',
                stderr="",
            ),
        ]
    )
    monkeypatch.setattr(
        k8s_ops,
        "run_command",
        lambda command, **kwargs: next(results),
    )
    monkeypatch.setattr(k8s_ops.time, "sleep", lambda _: None)

    service = k8s_ops.find_envoy_service(
        env={"KUBECONFIG": "test-kubeconfig"},
        timeout_seconds=1.0,
        poll_interval_seconds=0.001,
    )

    assert service == "envoy-shop"


def test_port_forwards_are_terminated_when_smoke_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeProcess:
        def __init__(self) -> None:
            self.returncode: int | None = None

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.returncode = 0

        def wait(self, timeout: float) -> int:
            return 0

        def kill(self) -> None:
            self.returncode = -9

    processes: list[FakeProcess] = []

    def fake_popen(*args, **kwargs) -> FakeProcess:
        process = FakeProcess()
        processes.append(process)
        return process

    monkeypatch.setattr(k8s_ops, "find_envoy_service", lambda **kwargs: "envoy-shop")
    monkeypatch.setattr(k8s_ops.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(k8s_ops, "_wait_for_ready_urls", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        k8s_ops,
        "run_command",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("smoke failed")),
    )

    with pytest.raises(RuntimeError, match="smoke failed"):
        k8s_ops.run_smoke_with_port_forwards(env={"KUBECONFIG": "test-kubeconfig"})

    assert len(processes) == 2
    assert all(process.returncode == 0 for process in processes)


def test_diagnostics_bound_command_time_and_log_volume(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []
    initial_results = iter(
        [SimpleNamespace(returncode=0, stdout="", stderr="") for _ in range(4)]
        + [
            SimpleNamespace(
                returncode=0,
                stdout=(
                    '{"items": [{"metadata": '
                    '{"namespace": "shop", "name": "shop-api"}}]}'
                ),
                stderr="",
            )
        ]
    )

    def run_diagnostic(command: list[str], **kwargs: Any) -> Any:
        calls.append((list(command), kwargs))
        if len(calls) <= 5:
            return next(initial_results)
        raise subprocess.TimeoutExpired(command, timeout=kwargs["timeout"])

    monkeypatch.setattr(k8s_ops, "run_command", run_diagnostic)

    k8s_ops.collect_diagnostics(env={"KUBECONFIG": "test-kubeconfig"})

    assert len(calls) == 7
    assert all(kwargs["timeout"] == 30.0 for _, kwargs in calls)
    assert all("--tail=100" in command for command, _ in calls[5:])
    assert "timed out after 30s" in capsys.readouterr().err


def test_diagnostics_skip_commands_after_total_deadline(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(k8s_ops, "DIAGNOSTIC_TOTAL_TIMEOUT_SECONDS", -1.0)

    def unexpected_command(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("no diagnostic command should run after the deadline")

    monkeypatch.setattr(k8s_ops, "run_command", unexpected_command)

    k8s_ops.collect_diagnostics(env={"KUBECONFIG": "test-kubeconfig"})

    assert "overall diagnostics deadline was reached" in capsys.readouterr().err


def test_diagnostics_redact_passwords_tokens_and_url_credentials() -> None:
    source = (
        '{"password": "sre_agent_dev_only", "token": "secret-token"} '
        "amqp://sre_agent:sre_agent_dev_only@shop-rabbitmq:5672/"
    )

    redacted = k8s_ops.redact_sensitive_text(source)

    assert "sre_agent_dev_only" not in redacted
    assert "secret-token" not in redacted
    assert "amqp://[REDACTED]@shop-rabbitmq" in redacted
