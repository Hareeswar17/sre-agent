from __future__ import annotations

import asyncio

import httpx
import pytest

from scripts import check_monitoring_env, verify_monitoring


def test_monitoring_password_guard_rejects_missing_and_blank_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(check_monitoring_env.PASSWORD_VARIABLE, raising=False)
    assert not check_monitoring_env.grafana_password_is_set()

    monkeypatch.setenv(check_monitoring_env.PASSWORD_VARIABLE, "  ")
    assert not check_monitoring_env.grafana_password_is_set()

    monkeypatch.setenv(check_monitoring_env.PASSWORD_VARIABLE, "set-but-not-displayed")
    assert check_monitoring_env.grafana_password_is_set()


def test_subprocess_environment_normalizes_windows_uppercase_password_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variable = check_monitoring_env.PASSWORD_VARIABLE
    password = "private-test-password"
    monkeypatch.setenv(variable, password)
    copied_environment = {
        "PATH": "test-path",
        variable.upper(): "stale-copied-value",
    }

    normalized = check_monitoring_env.normalize_subprocess_environment(
        copied_environment
    )

    assert variable.upper() not in normalized
    assert normalized[variable] == password
    assert normalized["PATH"] == "test-path"
    assert copied_environment[variable.upper()] == "stale-copied-value"


def test_monitoring_password_guard_fails_clearly_without_displaying_a_value(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(check_monitoring_env.PASSWORD_VARIABLE, raising=False)

    assert check_monitoring_env.main() == 1
    error = capsys.readouterr().err
    assert check_monitoring_env.PASSWORD_VARIABLE in error
    assert "local Terraform state" in error


def _prometheus_response(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/targets"):
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "activeTargets": [{"health": "up", "labels": {"job": "shop"}}]
                },
            },
        )
    expression = request.url.params.get("query", "")
    if expression == "count by (service) (http_requests_total)":
        result = [
            {"metric": {"service": service}, "value": [1, "1"]}
            for service in sorted(verify_monitoring.REQUIRED_SERVICES)
        ]
    elif expression in verify_monitoring.REQUIRED_RABBITMQ_METRICS:
        result = [{"metric": {"queue": "payment.order-events"}, "value": [1, "0"]}]
    else:
        result = []
    return httpx.Response(200, json={"status": "success", "data": {"result": result}})


def test_verify_monitoring_requires_all_targets_services_and_rabbit_metrics() -> None:
    asyncio.run(
        verify_monitoring.verify_monitoring(
            prometheus_url="http://prometheus.test",
            timeout_seconds=0.5,
            poll_interval_seconds=0.001,
            transport=httpx.MockTransport(_prometheus_response),
        )
    )


def test_verify_monitoring_times_out_if_any_target_or_required_metric_is_missing() -> (
    None
):
    def unhealthy_response(request: httpx.Request) -> httpx.Response:
        response = _prometheus_response(request)
        if request.url.path.endswith("/targets"):
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {"activeTargets": [{"health": "down"}]},
                },
            )
        if request.url.params.get("query") == "rabbitmq_detailed_queue_consumers":
            return httpx.Response(
                200, json={"status": "success", "data": {"result": []}}
            )
        return response

    with pytest.raises(
        verify_monitoring.MonitoringVerificationError, match="targets not UP"
    ):
        asyncio.run(
            verify_monitoring.verify_monitoring(
                prometheus_url="http://prometheus.test",
                timeout_seconds=0.1,
                poll_interval_seconds=0.001,
                transport=httpx.MockTransport(unhealthy_response),
            )
        )


def test_verify_monitoring_fails_when_a_service_metric_is_missing() -> None:
    def missing_payment_metric(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/targets"):
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {"activeTargets": [{"health": "up"}]},
                },
            )
        if (
            request.url.params.get("query")
            == "count by (service) (http_requests_total)"
        ):
            services = sorted(verify_monitoring.REQUIRED_SERVICES - {"payments"})
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "result": [
                            {"metric": {"service": service}, "value": [1, "1"]}
                            for service in services
                        ]
                    },
                },
            )
        return _prometheus_response(request)

    with pytest.raises(
        verify_monitoring.MonitoringVerificationError,
        match="http_requests_total missing service labels: payments",
    ):
        asyncio.run(
            verify_monitoring.verify_monitoring(
                prometheus_url="http://prometheus.test",
                timeout_seconds=0.1,
                poll_interval_seconds=0.001,
                transport=httpx.MockTransport(missing_payment_metric),
            )
        )


def test_verify_monitoring_polls_until_all_checks_pass() -> None:
    target_requests = 0

    def recovering_response(request: httpx.Request) -> httpx.Response:
        nonlocal target_requests
        if request.url.path.endswith("/targets"):
            target_requests += 1
            if target_requests == 1:
                return httpx.Response(
                    200,
                    json={
                        "status": "success",
                        "data": {"activeTargets": [{"health": "down"}]},
                    },
                )
        return _prometheus_response(request)

    asyncio.run(
        verify_monitoring.verify_monitoring(
            prometheus_url="http://prometheus.test",
            timeout_seconds=0.5,
            poll_interval_seconds=0.001,
            transport=httpx.MockTransport(recovering_response),
        )
    )
    assert target_requests >= 2
