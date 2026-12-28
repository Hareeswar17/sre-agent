from __future__ import annotations

from pathlib import Path

import pytest

from scripts import deploy_local


def test_deploy_runs_existing_targets_then_waits_and_smokes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def record_target(make_command: str, target: str, *, env: dict[str, str]) -> None:
        calls.append(("make", target))
        assert make_command == "make"
        if target != "cluster-up":
            assert Path(env["KUBECONFIG"]) == Path("C:/kind/kubeconfig")

    monkeypatch.setattr(deploy_local, "run_make_target", record_target)
    monkeypatch.setattr(
        deploy_local,
        "terraform_kubeconfig_path",
        lambda: Path("C:/kind/kubeconfig"),
    )
    monkeypatch.setattr(
        deploy_local,
        "wait_for_rollouts",
        lambda resources, **kwargs: calls.append(("rollouts", ",".join(resources))),
    )
    monkeypatch.setattr(
        deploy_local,
        "run_command",
        lambda command, **kwargs: calls.append(("command", " ".join(command))),
    )
    monkeypatch.setattr(
        deploy_local,
        "wait_for_http_route",
        lambda **kwargs: calls.append(("route", "shop-gateway")),
    )
    monkeypatch.setattr(
        deploy_local,
        "run_smoke_with_port_forwards",
        lambda **kwargs: calls.append(("smoke", "scripts/smoke.py")),
    )

    deploy_local.deploy("make")

    assert [target for kind, target in calls if kind == "make"] == [
        "cluster-up",
        "images-build",
        "images-load",
        "shop-install",
    ]
    assert calls[-1] == ("smoke", "scripts/smoke.py")
    assert calls.index(("route", "shop-gateway")) < calls.index(
        ("smoke", "scripts/smoke.py")
    )
