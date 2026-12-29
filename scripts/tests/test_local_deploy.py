from __future__ import annotations

from pathlib import Path

import pytest

from scripts import check_monitoring_env, deploy_local


def test_main_fails_fast_without_password_or_collecting_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(check_monitoring_env.PASSWORD_VARIABLE, raising=False)
    monkeypatch.setattr(deploy_local, "_fallback_environment", dict)
    monkeypatch.setattr(
        deploy_local,
        "deploy",
        lambda _: pytest.fail("deployment should not start without the password"),
    )
    monkeypatch.setattr(
        deploy_local,
        "collect_diagnostics",
        lambda **_: pytest.fail("diagnostics should not run for a preflight failure"),
    )

    assert deploy_local.main() == 1

    captured = capsys.readouterr()
    assert "TF_VAR_grafana_admin_password is required" in captured.err
    assert "sre_agent_dev_only" not in captured.err


def test_main_reads_password_from_os_environment_not_copied_mapping(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    variable = check_monitoring_env.PASSWORD_VARIABLE
    password = "private-test-password"
    monkeypatch.setenv(variable, password)
    monkeypatch.setattr(
        deploy_local,
        "_fallback_environment",
        lambda: {variable.upper(): password},
    )
    deployed: list[str] = []

    def record_deploy(make_command: str) -> None:
        deployed.append(make_command)

    monkeypatch.setattr(deploy_local, "deploy", record_deploy)

    assert deploy_local.main() == 0

    assert deployed
    assert password not in capsys.readouterr().out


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
