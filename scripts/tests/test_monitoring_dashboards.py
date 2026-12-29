from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DASHBOARD_DIRECTORY = (
    Path(__file__).resolve().parents[2] / "deploy" / "monitoring" / "dashboards"
)


def _dashboards() -> dict[str, dict[str, Any]]:
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in DASHBOARD_DIRECTORY.glob("*.json")
    }


def test_service_red_dashboard_has_variables_and_excludes_health_routes() -> None:
    dashboard = _dashboards()["service-red"]
    variables = {item["name"] for item in dashboard["templating"]["list"]}
    assert {"DS_PROMETHEUS", "service"} <= variables

    red_queries = [
        target["expr"]
        for panel in dashboard["panels"]
        for target in panel["targets"]
        if "http_requests_total" in target["expr"]
        or "http_request_duration_seconds_bucket" in target["expr"]
    ]
    assert len(red_queries) >= 5
    assert all('route!~"/healthz|/readyz|/metrics"' in query for query in red_queries)
    assert " or on (service) " in dashboard["panels"][1]["targets"][0]["expr"]
    assert "payments_processed_total" in json.dumps(dashboard["panels"][-1])
    assert "payment_event_failures_total" in json.dumps(dashboard["panels"][-1])


def test_resources_dashboard_includes_pod_limits_oom_and_all_queue_metrics() -> None:
    dashboard = _dashboards()["resources-queues"]
    serialized = json.dumps(dashboard)
    assert {"DS_PROMETHEUS", "service"} <= {
        item["name"] for item in dashboard["templating"]["list"]
    }
    assert "kube_pod_container_resource_limits" in serialized
    assert "kube_pod_container_status_restarts_total" in serialized
    assert 'reason=\\"OOMKilled\\"' in serialized
    for metric in (
        "rabbitmq_detailed_queue_messages_ready",
        "rabbitmq_detailed_queue_messages_unacked",
        "rabbitmq_detailed_queue_consumers",
    ):
        assert metric in serialized
