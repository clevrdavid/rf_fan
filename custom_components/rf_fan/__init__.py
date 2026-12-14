"""RF Device with Learning.

A learn-and-replay Home Assistant integration for RF devices: capture your
remote's codes with a Broadlink RM Pro / RM4 Pro through a guided wizard, then
transmit them through Home Assistant's remote or radio_frequency platform.
Fans, covers (blinds/awnings), lights and buttons are all set up from the UI.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import (
    CONF_CLEAN,
    CONF_COMMANDS,
    CONF_CUSTOMS,
    CONF_DIRECT,
    CONF_METHOD,
    CONF_OVERRIDE,
    CONF_REMOTE,
    CONF_SUB_ENTITIES,
    CONF_TRANSMITTER,
    ENTITY_TYPE_BUTTON,
    ENTRY_MINOR_VERSION,
    GENERIC,
    NATIVE,
)
from .packets import original_packet
from .routing import native_remote

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.FAN, Platform.COVER, Platform.LIGHT, Platform.BUTTON]


def _legacy_method(hass: HomeAssistant, data: dict[str, Any]) -> str:
    """Migrate a legacy entry once, without depending on live device state."""
    commands = data.get(CONF_COMMANDS)
    transmitter = data.get(CONF_TRANSMITTER)
    if not commands or not transmitter or data[CONF_CLEAN] or data.get(CONF_OVERRIDE):
        return GENERIC
    for command in commands.values():
        try:
            packet = original_packet(command)
        except (ValueError, TypeError):
            # Keep the stored command intact. Report malformed data on use.
            return GENERIC
        if not packet or not native_remote(
            hass, transmitter, packet, data.get(CONF_REMOTE)
        ):
            return GENERIC
    return NATIVE


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Keep legacy buttons and store independent learning and replay settings."""
    if entry.version > 2:
        return False
    if entry.version == 2 and entry.minor_version >= ENTRY_MINOR_VERSION:
        return True

    data = dict(entry.data)
    if entry.version == 1:
        _LOGGER.info(
            "rf_fan: migrating config entry '%s' from version 1 to 2", entry.title
        )
        # Convert each legacy custom button into a sub-entity record.
        legacy_customs = data.pop(CONF_CUSTOMS, [])
        sub_entities = list(data.get(CONF_SUB_ENTITIES, []))

        existing = {
            sub.get("key_prefix")
            for sub in sub_entities
            if sub.get("entity_type") == ENTITY_TYPE_BUTTON
        }
        for custom in legacy_customs:
            key = custom.get("key")
            if key in existing:
                continue
            if not key or key not in data.get(CONF_COMMANDS, {}):
                # Keep unlearned definitions, too.
                data.setdefault(CONF_CUSTOMS, []).append(custom)
                continue
            sub_entities.append(
                {
                    "entity_type": ENTITY_TYPE_BUTTON,
                    "name": custom.get("name") or key,
                    "key_prefix": key,
                }
            )
            existing.add(key)

        data[CONF_SUB_ENTITIES] = sub_entities

        _LOGGER.info(
            "rf_fan: migration complete — %d custom button(s) converted to sub-entities",
            len(sub_entities) - len(entry.data.get(CONF_SUB_ENTITIES, [])),
        )

    # Until 2.2 the direct capture flag also requested a cleaned, repeated frame.
    data.setdefault(
        CONF_CLEAN, data.get(CONF_DIRECT, False) and data.get(CONF_METHOD) != NATIVE
    )
    if data.get(CONF_METHOD) in (None, "auto"):
        data[CONF_METHOD] = _legacy_method(hass, data)
        _LOGGER.info("Migrated %s to %s replay", entry.title, data[CONF_METHOD])
    hass.config_entries.async_update_entry(
        entry, data=data, version=2, minor_version=ENTRY_MINOR_VERSION
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up from a config entry."""
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when its options change (e.g. after re-learning)."""
    await hass.config_entries.async_reload(entry.entry_id)
