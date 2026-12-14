"""Replay original Broadlink captures or send generic OOK commands."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.radio_frequency import (
    ModulationType,
    RadioFrequencyCommand,
    async_get_transmitters,
    async_send_command,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import (
    CLEAN_REPEAT,
    CONF_CLEAN,
    CONF_FREQUENCY,
    CONF_METHOD,
    CONF_OVERRIDE,
    CONF_REMOTE,
    CONF_TRANSMITTER,
    DEFAULT_FREQUENCY,
    GENERIC,
    NATIVE,
)
from .mercator import clean_frame
from .packets import original_packet
from .routing import native_remote


class CapturedCommand(RadioFrequencyCommand):
    """Expose signed OOK durations through Core's RF command API."""

    def __init__(
        self, *, frequency: int, timings: list[int], repeat_count: int = 0
    ) -> None:
        """Initialise from decoded raw timings."""
        super().__init__(
            frequency=frequency,
            modulation=ModulationType.OOK,
            repeat_count=repeat_count,
        )
        self._timings = timings

    def get_raw_timings(self) -> list[int]:
        """Return the signed alternating microsecond timings."""
        return self._timings


# Drop leading/trailing gaps longer than this (microseconds). Direct captures can
# include tens of milliseconds (up to seconds) of idle before/after the real code;
# transmitting that desyncs some receivers - notably the Mercator FRM97 - and it
# isn't part of the signal. Real inter-frame gaps are well under this.
_IDLE_TRIM_US = 20000


def _trim_idle(timings: list[int]) -> list[int]:
    """Drop huge leading/trailing idle gaps from a captured pulse train."""
    ts = [int(t) for t in timings]
    while ts and (ts[0] < 0 or ts[0] > _IDLE_TRIM_US):
        ts.pop(0)
    while ts and abs(ts[-1]) > _IDLE_TRIM_US:
        ts.pop()
    return ts


async def async_send_stored(
    hass: HomeAssistant, settings: Mapping[str, Any], data: Mapping[str, Any]
) -> None:
    """Use only the configured method. Never retry a failed toggle elsewhere."""
    transmitter = settings[CONF_TRANSMITTER]
    method = settings.get(CONF_METHOD)
    if method not in (NATIVE, GENERIC):
        raise HomeAssistantError(
            "Select Native Broadlink or Generic RF in transmission settings."
        )
    clean = settings.get(CONF_CLEAN, False)
    override = settings.get(CONF_OVERRIDE, False)
    state = hass.states.get(transmitter)
    # A transmitter reports unknown until the first successful send.
    if state is None or state.state == "unavailable":
        raise HomeAssistantError(f"RF transmitter unavailable: {transmitter}")

    try:
        packet = original_packet(data)
    except (ValueError, TypeError) as err:
        raise HomeAssistantError(f"Invalid stored RF packet: {err}") from err

    frequency = settings.get(CONF_FREQUENCY, DEFAULT_FREQUENCY)
    if packet and packet.carrier_hz and not override:
        frequency = packet.carrier_hz
    elif not override:
        frequency = data.get("detected_frequency_hz") or frequency
    if type(frequency) is not int or frequency <= 0:
        raise HomeAssistantError("RF frequency must be a positive integer in Hz")
    if transmitter not in async_get_transmitters(hass, frequency, ModulationType.OOK):
        raise HomeAssistantError(
            f"{transmitter} does not support OOK at {frequency} Hz"
        )

    if method == NATIVE:
        if not packet or clean or override:
            raise HomeAssistantError(
                "Native Broadlink needs an unmodified packet. Use Generic RF for edited signals."
            )
        remote = native_remote(hass, transmitter, packet, settings.get(CONF_REMOTE))
        if not remote:
            raise HomeAssistantError(
                "No compatible Broadlink remote is paired with this transmitter."
            )
        if not hass.states.is_state(remote, "on"):
            raise HomeAssistantError(f"Broadlink remote off or unavailable: {remote}")
        await hass.services.async_call(
            "remote",
            "send_command",
            {"entity_id": remote, "command": f"b64:{data['b64']}", "num_repeats": 1},
            blocking=True,
        )
        return
    timings = packet.timings if packet else data.get("timings")
    if not isinstance(timings, list) or not all(type(t) is int and t for t in timings):
        raise HomeAssistantError("Missing or invalid RF timings")
    timings = _trim_idle(timings)
    if clean:
        timings = clean_frame(timings)
    if any(
        (duration > 0) != (index % 2 == 0) for index, duration in enumerate(timings)
    ):
        raise HomeAssistantError("RF marks and spaces must alternate")
    if not timings:
        raise HomeAssistantError("No RF pulses remain after trimming")
    command = CapturedCommand(
        frequency=frequency, timings=timings, repeat_count=CLEAN_REPEAT if clean else 0
    )
    await async_send_command(hass, transmitter, command)
