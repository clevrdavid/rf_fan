"""Build and send learned RF codes through the radio_frequency platform."""

from __future__ import annotations

from base64 import b64decode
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
    AUTO,
    CLEAN_REPEAT,
    CONF_DIRECT,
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
from .packets import parse_packet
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
    """Choose a route before sending. Never retry a failed toggle elsewhere."""
    transmitter = settings[CONF_TRANSMITTER]
    method = settings.get(CONF_METHOD, AUTO)
    clean = settings.get(CONF_DIRECT, False)
    override = settings.get(CONF_OVERRIDE, False)
    state = hass.states.get(transmitter)
    # A transmitter reports unknown until the first successful send.
    if state is None or state.state == "unavailable":
        raise HomeAssistantError(f"RF transmitter unavailable: {transmitter}")

    timings = data.get("timings")
    encoded = data.get("b64")
    packet = None
    original = False
    if encoded:
        try:
            raw = b64decode(encoded, validate=True)
            packet = parse_packet(raw)
        except (ValueError, TypeError) as err:
            raise HomeAssistantError(f"Invalid stored RF packet: {err}") from err
        original = packet.matches(raw, timings)
        if original:
            timings = packet.timings

    frequency = settings.get(CONF_FREQUENCY, DEFAULT_FREQUENCY)
    if original and packet and packet.carrier_hz and not override:
        frequency = packet.carrier_hz
    elif not override:
        frequency = data.get("detected_frequency_hz") or frequency
    if type(frequency) is not int or frequency <= 0:
        raise HomeAssistantError("RF frequency must be a positive integer in Hz")
    if transmitter not in async_get_transmitters(hass, frequency, ModulationType.OOK):
        raise HomeAssistantError(
            f"{transmitter} does not support OOK at {frequency} Hz"
        )

    remote = None
    if method != GENERIC and original and packet and not clean and not override:
        remote = native_remote(hass, transmitter, packet, settings.get(CONF_REMOTE))
    if remote:
        if not hass.states.is_state(remote, "on"):
            raise HomeAssistantError(f"Broadlink remote off or unavailable: {remote}")
        await hass.services.async_call(
            "remote",
            "send_command",
            {"entity_id": remote, "command": f"b64:{encoded}", "num_repeats": 1},
            blocking=True,
        )
        return
    if method == NATIVE:
        raise HomeAssistantError(
            "Native replay needs an associated compatible Broadlink remote and an unmodified packet. Select Auto or Generic RF."
        )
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
