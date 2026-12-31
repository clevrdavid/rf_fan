"""Optional raw learning adapter for Core's Broadlink device wrapper.

remote.learn_command stores a named code without returning it. We need raw
pulses for cleaning, portable replay and testing before committing the entry.
Only this adapter touches Core's integration data or driver exception types.
"""

from __future__ import annotations

import asyncio
import logging
from base64 import b64encode
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from functools import partial
from importlib import import_module
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import BROADLINK_DOMAIN
from .packets import parse_packet

_LOGGER = logging.getLogger(__name__)
LEARNING_TIMEOUT = 30
_BUSY: set[str] = set()
_RESERVED: dict[str, object] = {}


def release_learner(device: Any, owner: object) -> None:
    """Release the reservation between the sweep and the second button press."""
    if device is not None and _RESERVED.get(device.mac_address) is owner:
        del _RESERVED[device.mac_address]


def find_rf_devices(hass: HomeAssistant) -> dict[str, Any]:
    """Map Core config entry IDs to available RF learners."""
    devices = getattr(hass.data.get(BROADLINK_DOMAIN), "devices", {})
    return {
        key: device
        for key, device in devices.items()
        if hasattr(device.api, "sweep_frequency") and device.available
    }


async def _learn[T](
    device: Any,
    operation: Callable[[], Awaitable[T]],
    *,
    cancel_on_error: bool = True,
) -> T:
    """One operation per learner. Each capture explicitly retunes the radio."""
    key = device.mac_address
    if key in _BUSY or key in _RESERVED:
        raise HomeAssistantError("Broadlink is already learning")
    if not device.available:
        raise HomeAssistantError("Broadlink is unavailable")
    _BUSY.add(key)
    try:
        async with asyncio.timeout(LEARNING_TIMEOUT):
            return await operation()
    except (Exception, asyncio.CancelledError):
        if not cancel_on_error:
            # capture_rf owns its window, including cancellation and release.
            raise
        try:
            async with asyncio.timeout(5):
                await device.async_request(device.api.cancel_sweep_frequency)
        except Exception:
            _LOGGER.warning("Could not cancel Broadlink learning", exc_info=True)
        raise
    finally:
        _BUSY.discard(key)


async def async_sweep_frequency(
    device: Any, *, owner: object | None = None
) -> float | None:
    """Return MHz. Some older models report a lock without a frequency."""

    async def sweep() -> float | None:
        await device.async_request(device.api.sweep_frequency)
        while True:
            await asyncio.sleep(0.5)
            found, mhz = await device.async_request(device.api.check_frequency)
            if found:
                return mhz or None

    mhz = await _learn(device, sweep)
    if owner is not None:
        _RESERVED[device.mac_address] = owner
    return mhz


def _capture_data(raw: bytes) -> dict[str, Any]:
    """Keep the device's exact packet for native replay and decode for generic RF."""
    packet = parse_packet(raw)
    return {
        "b64": b64encode(raw).decode("ascii"),
        "timings": packet.timings,
        "repeat": packet.repeat,
        "length": len(packet.timings),
    }


async def _capture_at_frequency(api: Any, frequency: float) -> dict[str, Any]:
    """Let Core's driver poll, re-arm and close the known-carrier window."""
    # _learn owns the deadline. Keep listening if the first packet isn't valid RF.
    window = api.capture_rf(window=0, frequency=frequency, stop_after_first=False)
    async with aclosing(window):
        async for signal in window:
            try:
                return _capture_data(signal.packet)
            except ValueError as err:
                _LOGGER.debug(
                    "Ignoring invalid RF capture at %s MHz: %s", frequency, err
                )
    raise TimeoutError("Broadlink stopped listening before a valid RF signal arrived")


async def async_capture_packet(
    device: Any, frequency: float | None = None, *, owner: object | None = None
) -> dict[str, Any]:
    """Capture at the specified MHz using the already authenticated device."""

    if owner is not None:
        release_learner(device, owner)
    if frequency is not None:
        return await _learn(
            device,
            partial(device.async_request, _capture_at_frequency, device.api, frequency),
            cancel_on_error=False,
        )

    async def capture_locked() -> dict[str, Any]:
        # Older devices may report a lock without returning MHz. Passing None
        # to capture_rf would start another sweep and lose the current lock.
        errors = await asyncio.to_thread(import_module, "broadlink_async.exceptions")
        await device.async_request(device.api.find_rf_packet, None)
        while True:
            await asyncio.sleep(0.5)
            try:
                raw = await device.async_request(device.api.check_data)
            except (errors.ReadError, errors.StorageError):
                continue
            if raw:
                return _capture_data(raw)

    return await _learn(device, capture_locked)
