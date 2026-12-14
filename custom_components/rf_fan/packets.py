"""Read RF captures without requiring a Broadlink driver on replay hosts.

Layout and tick follow broadlink_async.remote 1.4.1 (is_rm4_rf_packet,
rf_carrier_mhz, data_to_pulses). Reject truncated data instead of clipping it.
"""

from base64 import b64decode
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

_TICK_US = 8192 / 269


def _pulses(payload: bytes, tick: float) -> list[int]:
    timings = []
    index = 0
    while index < len(payload):
        ticks = payload[index]
        index += 1
        if not ticks:
            if index + 2 > len(payload):
                raise ValueError("Incomplete extended RF duration")
            ticks = int.from_bytes(payload[index : index + 2], "big")
            index += 2
        if not ticks:
            raise ValueError("Zero RF duration")
        duration = round(ticks * tick)
        timings.append(-duration if len(timings) % 2 else duration)
    if not timings:
        raise ValueError("Empty RF pulse train")
    return timings


@dataclass(frozen=True)
class Packet:
    """A validated capture. RM4 frames are inline, never repeated by byte 1."""

    timings: list[int]
    repeat: int
    carrier_hz: int | None
    kind: int

    def matches(self, raw: bytes, stored: list[int] | None) -> bool:
        """Identify unmodified captures, including RF Fan 1.1's old decoder."""
        if stored is None or self.timings == stored:
            return True
        try:
            return stored == _pulses(
                raw[4 : 4 + int.from_bytes(raw[2:4], "little")], 32.84
            )
        except ValueError:
            return False


def parse_packet(raw: bytes) -> Packet:
    """Ignore transport padding outside the little-endian length field."""
    if len(raw) < 4:
        raise ValueError("Short RF packet header")
    kind, flags = raw[:2]
    end = 4 + int.from_bytes(raw[2:4], "little")
    if end > len(raw):
        raise ValueError("Truncated RF packet")
    payload = raw[4:end]
    khz = int.from_bytes(payload[:4], "little")
    carrier = len(payload) >= 4 and 300_000 <= khz <= 950_000
    if kind == 0xB1 or (kind != 0x26 and flags == 0xC0 and carrier):
        if not carrier:
            raise ValueError("Missing or invalid RM4 RF carrier")
        return Packet(_pulses(payload[4:], _TICK_US), 0, khz * 1000, kind)
    if kind not in {0xB2, 0xB4, 0xD7}:
        raise ValueError(f"Unsupported RF format 0x{kind:02X}")
    return Packet(_pulses(payload, _TICK_US), flags, None, kind)


def original_packet(data: Mapping[str, Any]) -> Packet | None:
    """Return a validated original capture unless the timings were customized."""
    if not isinstance(data, Mapping):
        raise TypeError("Invalid stored RF command")
    if not (encoded := data.get("b64")):
        return None
    raw = b64decode(encoded, validate=True)
    packet = parse_packet(raw)
    return packet if packet.matches(raw, data.get("timings")) else None
