from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

DASHBOARD_DIRECTORY = (
    Path(__file__).resolve().parents[2] / "deploy" / "monitoring" / "dashboards"
)


def _alloy_replacer(template: str) -> Callable[[re.Match[str]], str]:
    def replace(match: re.Match[str]) -> str:
        return re.sub(
            r"\$(\d+)",
            lambda group: match.group(int(group.group(1))) or "",
            template,
        )

    return replace


def _dashboards() -> dict[str, dict[str, Any]]:
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in DASHBOARD_DIRECTORY.glob("*.json")
    }


def _apply_alloy_replacements(
    expressions: list[str],
    replacements: list[str],
    line: str,
) -> str:
    for expression, replacement in zip(expressions, replacements, strict=True):
        line = re.sub(expression, _alloy_replacer(replacement), line)
    return line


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


def test_logs_dashboard_has_safe_filters_and_request_timeline() -> None:
    dashboard = _dashboards()["logs"]
    variables = {item["name"]: item for item in dashboard["templating"]["list"]}
    assert variables["service"]["multi"] is True
    assert variables["level"]["type"] == "query"
    assert variables["request_id"]["type"] == "textbox"
    assert variables["request_id"]["current"]["value"] == ""

    queries = {
        panel["title"]: panel["targets"][0]["expr"]
        for panel in dashboard["panels"]
    }
    assert "sum by (service, level)" in queries["Log volume by service and level"]
    assert 'level=~"error|critical|fatal"' in queries["Error logs"]
    assert ".*${request_id:regex}.*" in queries[
        "Filtered logs (empty request_id shows all matching logs)"
    ]
    assert '| json | request_id=${request_id:doublequote}' in queries[
        "Cross-service request timeline"
    ]
    assert all(
        "request_id" not in query
        for title, query in queries.items()
        if title in {"Log volume by service and level", "Error logs"}
    )


def test_alloy_pipeline_scopes_read_only_collection_and_redacts_before_writing() -> None:
    config = (
        DASHBOARD_DIRECTORY.parent / "alloy-config.alloy"
    ).read_text(encoding="utf-8")
    values = (DASHBOARD_DIRECTORY.parent / "alloy-values.yaml").read_text(
        encoding="utf-8"
    )

    assert 'names = ["shop", "agent"]' in config
    assert 'target_label  = "namespace"' in config
    assert 'target_label  = "service"' in config
    assert 'target_label  = "pod"' in config
    assert re.search(r'values\s*=\s*\{\s*level\s*=\s*"level",', config)
    assert re.search(r'level\s*=\s*"level",', config)
    assert re.search(r'timestamp\s*=\s*"timestamp",', config)
    assert re.search(r'action_on_failure\s*=\s*"skip"', config)
    assert "password|passwd|pwd|token|access" in config
    assert "authorization" in config
    assert "(?:" not in config
    assert "loki.source.kubernetes" in config
    assert "stage.drop" not in config
    assert "request_id" not in config
    assert "order_id" not in config
    assert "event_id" not in config
    assert "type: deployment" in values
    assert "replicas: 1" in values
    assert "verbs:\n        - get\n        - list\n        - watch" in values
    assert "create: false" in values

    expressions = [
        json.loads(value)
        for value in re.findall(r'expression\s*=\s*("(?:\\.|[^"])*")', config)
    ]
    replacements = [
        json.loads(value)
        for value in re.findall(r'replace\s*=\s*("(?:\\.|[^"])*")', config)
    ]
    secret_examples = (
        ("postgres://user:db-secret@postgres/shop", "db-secret"),
        ('{"authorization":"Bearer auth-secret"}', "auth-secret"),
        ('{"password":"json-secret"}', "json-secret"),
        ('{"password":"json secret phrase","level":"info"}', "json secret phrase"),
        ("password='quoted secret phrase'", "quoted secret phrase"),
    )
    for line, secret in secret_examples:
        redacted = _apply_alloy_replacements(expressions, replacements, line)
        assert secret not in redacted
        assert "[REDACTED]" in redacted

    assert json.loads(
        _apply_alloy_replacements(
            expressions,
            replacements,
            '{"password":"json secret phrase","level":"info"}',
        )
    )["level"] == "info"
