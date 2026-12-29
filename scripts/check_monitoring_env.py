"""Fail before Terraform runs when the Grafana admin password is missing."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

PASSWORD_VARIABLE = "TF_VAR_grafana_admin_password"
ERROR_MESSAGE = (
    f"{PASSWORD_VARIABLE} is required before managing the local cluster. "
    "Set a non-empty value before make cluster-up, make deploy, or "
    "make cluster-down. It is stored in local Terraform state; do not commit "
    "or print it."
)


def grafana_password_is_set() -> bool:
    """Return whether Terraform's Grafana password variable is non-blank."""
    return bool(os.environ.get(PASSWORD_VARIABLE, "").strip())


def normalize_subprocess_environment(
    environment: Mapping[str, str],
) -> dict[str, str]:
    """Copy an environment and set Terraform's variable using exact casing."""
    normalized = dict(environment)
    variable_name = PASSWORD_VARIABLE.casefold()
    for key in tuple(normalized):
        if key.casefold() == variable_name:
            del normalized[key]

    password = os.environ.get(PASSWORD_VARIABLE)
    if password is not None:
        normalized[PASSWORD_VARIABLE] = password
    return normalized


def main() -> int:
    """Validate the required environment variable without displaying its value."""
    if not grafana_password_is_set():
        print(ERROR_MESSAGE, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
