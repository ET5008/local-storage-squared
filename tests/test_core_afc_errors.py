"""
A8 feature-1 acceptance gap: device_info must propagate A2 source errors when
the *real* AfcSource maps a pymobiledevice3 failure — "tested with FakeSource
AND mocked AFC errors".

The existing tests in tests/test_core.py cover the FakeSource side (via
FakeSource subclasses) and the CLI env seam. These tests close the other half:
they drive the genuine ``AfcSource`` with its injectable seams (``_connect`` /
``_service_present``) raising the raw pymobiledevice3 exceptions, so that
``AfcSource._map_error`` produces the mapped A2 error, and assert that
``core.device_info`` propagates it (with its fix message). A second group uses
``unittest.mock`` to patch ``AfcSource``'s construction/seam so the assertion
that "AFC is mocked" is literal.

No production code is touched.
"""

from __future__ import annotations

from unittest import mock

import pytest

from local_storage_squared import core
from local_storage_squared.sources import afc as afc_mod
from local_storage_squared.sources.afc import AfcSource
from local_storage_squared.sources.base import (
    ConnectionFailed,
    DeviceLocked,
    DeviceUntrusted,
    NoDriver,
)

# Raw pymobiledevice3 exception classes that AfcSource._map_error translates.
pmd3_exceptions = pytest.importorskip("pymobiledevice3.exceptions")


def _afc_factory_with_connect_raising(exc: BaseException) -> core.SourceFactory:
    """Return a factory that builds a real AfcSource whose connect seam raises.

    The ``_connect`` seam is the coroutine AfcSource awaits inside
    ``_ensure_connected``; raising from it exercises the real mapping path
    (``_map_error``) rather than any fake. ``_service_present`` is forced True
    so the connect attempt — not the driver probe — is what fails.
    """

    async def connect():
        raise exc

    def factory() -> AfcSource:
        return AfcSource(_connect=connect, _service_present=lambda: True)

    return factory


# ---------------------------------------------------------------------------
# Real AfcSource + raw pmd3 exceptions -> mapped A2 error propagates
# ---------------------------------------------------------------------------


def test_device_info_propagates_locked_from_afcsource():
    factory = _afc_factory_with_connect_raising(
        pmd3_exceptions.PasswordRequiredError("passcode")
    )
    with pytest.raises(DeviceLocked) as ei:
        core.device_info(factory)
    # Fix message is attached by AfcSource._map_error and must survive.
    assert "locked" in str(ei.value).lower()


def test_device_info_propagates_untrusted_from_afcsource():
    factory = _afc_factory_with_connect_raising(
        pmd3_exceptions.NotTrustedError("trust me")
    )
    with pytest.raises(DeviceUntrusted) as ei:
        core.device_info(factory)
    assert "trust" in str(ei.value).lower()


def test_device_info_propagates_connection_failed_from_afcsource():
    factory = _afc_factory_with_connect_raising(
        pmd3_exceptions.NoDeviceConnectedError("no device")
    )
    with pytest.raises(ConnectionFailed):
        core.device_info(factory)


def test_device_info_propagates_no_driver_from_afcsource():
    # NoDriver comes from the _service_present seam, before any connect.
    def factory() -> AfcSource:
        return AfcSource(
            _connect=_unreached_connect,
            _service_present=lambda: False,
        )

    with pytest.raises(NoDriver) as ei:
        core.device_info(factory)
    assert "apple" in str(ei.value).lower()


async def _unreached_connect():  # pragma: no cover - should never be awaited
    raise AssertionError("connect must not run when the driver is absent")


# ---------------------------------------------------------------------------
# Literally mocked AfcSource (unittest.mock) -> errors still propagate
# ---------------------------------------------------------------------------


def test_device_info_propagates_locked_with_patched_afc_connect():
    """Patch AfcSource's module-level default connect so a plain
    ``AfcSource()`` (as production builds it) raises a mapped DeviceLocked."""

    async def boom():
        raise pmd3_exceptions.PasswordRequiredError("passcode")

    with mock.patch.object(afc_mod, "_default_connect", boom), mock.patch.object(
        afc_mod, "_default_service_present", lambda: True
    ):
        with pytest.raises(DeviceLocked):
            core.device_info(lambda: AfcSource())


def test_device_info_propagates_untrusted_with_mock_afcsource():
    """Use a Mock standing in for AfcSource whose first device call raises the
    already-mapped A2 error, confirming device_info surfaces it and closes."""
    src = mock.Mock(spec=AfcSource)
    src.device_id.return_value = "udid-1"
    src.device_name.side_effect = DeviceUntrusted(
        "The phone hasn't trusted this computer."
    )

    with pytest.raises(DeviceUntrusted):
        core.device_info(lambda: src)

    # device_info must always close the source it opened.
    src.close.assert_called_once()
