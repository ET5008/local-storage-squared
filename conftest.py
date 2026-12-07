"""Root conftest: allow an empty test suite (no tests collected → exit 0)."""

import pytest


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:  # noqa: ARG001
    # pytest exits with code 5 when no tests are collected.
    # During scaffolding stages (A0) the test suite is intentionally empty.
    if exitstatus == 5:
        session.exitstatus = 0
