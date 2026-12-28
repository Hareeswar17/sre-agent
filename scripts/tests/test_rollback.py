from __future__ import annotations

import subprocess

import pytest

from scripts import rollback

VALID_SHA = "a" * 40
BASELINE_SHA = "b" * 40


def test_rejects_non_full_sha() -> None:
    with pytest.raises(rollback.RollbackValidationError, match="40-character"):
        rollback.validate_rollback_request(
            service="gateway",
            target_sha="abc123",
            baseline_sha=BASELINE_SHA,
            target_image_exists=True,
            baseline_migrations=set(),
            target_migrations=set(),
        )


def test_rejects_unknown_service() -> None:
    with pytest.raises(rollback.RollbackValidationError, match="Unknown service"):
        rollback.validate_rollback_request(
            service="billing",
            target_sha=VALID_SHA,
            baseline_sha=BASELINE_SHA,
            target_image_exists=True,
            baseline_migrations=set(),
            target_migrations=set(),
        )


def test_rejects_missing_target_image() -> None:
    with pytest.raises(rollback.RollbackValidationError, match="does not exist"):
        rollback.validate_rollback_request(
            service="payments",
            target_sha=VALID_SHA,
            baseline_sha=BASELINE_SHA,
            target_image_exists=False,
            baseline_migrations={"0001_create_payments.py"},
            target_migrations={"0001_create_payments.py"},
        )


def test_rejects_target_missing_a_baseline_migration() -> None:
    with pytest.raises(
        rollback.RollbackValidationError,
        match="lacks Alembic migration.*0002_add_outbox.py",
    ):
        rollback.validate_rollback_request(
            service="payments",
            target_sha=VALID_SHA,
            baseline_sha=BASELINE_SHA,
            target_image_exists=True,
            baseline_migrations={
                "0001_create_payments.py",
                "0002_add_outbox.py",
            },
            target_migrations={"0001_create_payments.py"},
        )


def test_accepts_valid_rollback_with_migrations_preserved() -> None:
    rollback.validate_rollback_request(
        service="orders",
        target_sha=VALID_SHA,
        baseline_sha=BASELINE_SHA,
        target_image_exists=True,
        baseline_migrations={"0001_create_orders.py", "0002_add_outbox.py"},
        target_migrations={"0001_create_orders.py", "0002_add_outbox.py"},
    )


def test_image_reference_matches_deploy_workflow_naming() -> None:
    assert rollback.image_reference("Owner/Shop", "gateway", VALID_SHA) == (
        f"ghcr.io/owner/shop-gateway:{VALID_SHA}"
    )


def test_helm_flag_check_fails_when_installed_flags_are_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outputs = iter(
        [
            subprocess.CompletedProcess(["helm"], 0, stdout="v3.18.4", stderr=""),
            subprocess.CompletedProcess(
                ["helm"], 0, stdout="--reuse-values --timeout", stderr=""
            ),
            subprocess.CompletedProcess(["helm"], 0, stdout="--timeout", stderr=""),
        ]
    )
    monkeypatch.setattr(rollback, "run_command", lambda *args, **kwargs: next(outputs))

    with pytest.raises(RuntimeError, match="missing required rollback workflow flags"):
        rollback.check_helm_flags()
