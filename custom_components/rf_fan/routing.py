"""Associate a transmitter only with remotes on its own Broadlink device."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import BROADLINK_DOMAIN
from .packets import Packet


def associated_remotes(hass: HomeAssistant, transmitter: str) -> list[str]:
    """Use both registry associations, including when multiple RMs are loaded."""
    registry = er.async_get(hass)
    tx = registry.async_get(transmitter)
    if (
        not tx
        or tx.platform != BROADLINK_DOMAIN
        or not tx.device_id
        or not tx.config_entry_id
    ):
        return []
    return [
        item.entity_id
        for item in er.async_entries_for_device(registry, tx.device_id)
        if item.domain == "remote"
        and item.device_id == tx.device_id
        and item.platform == BROADLINK_DOMAIN
        and item.config_entry_id == tx.config_entry_id
        and not item.disabled
    ]


def native_remote(
    hass: HomeAssistant, transmitter: str, packet: Packet, selected: str | None
) -> str | None:
    """Restrict raw replay to known model and packet families."""
    choices = associated_remotes(hass, transmitter)
    if selected is None and len(choices) == 1:
        selected = choices[0]
    if selected not in choices:
        return None
    tx = er.async_get(hass).async_get(transmitter)
    device = dr.async_get(hass).async_get(tx.device_id)
    model = (device.model or "").lower().replace(" ", "") if device else ""
    if packet.carrier_hz is not None:
        if model in {"rm4pro", "rm4cpro"}:
            return selected
    elif model in {"rmpro", "rmpro+", "rmplus", "rm4pro", "rm4cpro"}:
        return selected
    return None
