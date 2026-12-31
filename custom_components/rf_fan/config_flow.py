"""Config and options flows for rf_fan.

Setup is split into two screens:
  Screen 1 – device name, primary entity type, RF transmitter & frequency.
  Screen 2 – entity-specific options (speeds for fan, stop button for cover, etc.).
Then the wizard walks through learning each button.

The options flow (Configure) lets you re-learn existing buttons or add new
sub-entities (fan / cover / light / button) to an existing device.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import probatio
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.util import slugify

from .command import async_send_stored
from .const import (
    BROADLINK_DOMAIN,
    CMD_CLOSE,
    CMD_LIGHT,
    CMD_OFF,
    CMD_ON,
    CMD_OPEN,
    CMD_STOP,
    CONF_CLEAN,
    CONF_COMMANDS,
    CONF_CUSTOMS,
    CONF_DIRECT,
    CONF_ENTITY_TYPE,
    CONF_FREQUENCY,
    CONF_HAS_ON,
    CONF_HAS_STOP,
    CONF_LIGHT_MODE,
    CONF_METHOD,
    CONF_NAME,
    CONF_OVERRIDE,
    CONF_REMOTE,
    CONF_SPEED_COUNT,
    CONF_SUB_ENTITIES,
    CONF_TRANSMITTER,
    DEFAULT_FREQUENCY,
    DOMAIN,
    ENTITY_TYPE_BUTTON,
    ENTITY_TYPE_COVER,
    ENTITY_TYPE_FAN,
    ENTITY_TYPE_LIGHT,
    ENTRY_MINOR_VERSION,
    GENERIC,
    LIGHT_MODE_ON_OFF,
    LIGHT_MODE_TOGGLE,
    NATIVE,
)
from .rf import (
    async_capture_packet,
    async_sweep_frequency,
    find_rf_devices,
    release_learner,
)
from .routing import associated_remotes

_LOGGER = logging.getLogger(__name__)

FREQ_OPTIONS = [
    selector.SelectOptionDict(value=str(DEFAULT_FREQUENCY), label="433.92 MHz"),
    selector.SelectOptionDict(value="315000000", label="315 MHz"),
    selector.SelectOptionDict(value="868000000", label="868 MHz"),
    selector.SelectOptionDict(value="915000000", label="915 MHz"),
]

ENTITY_TYPE_OPTIONS = [
    selector.SelectOptionDict(value=ENTITY_TYPE_FAN, label="Ventilador (Fan)"),
    selector.SelectOptionDict(
        value=ENTITY_TYPE_COVER, label="Persiana / Toldo (Cover)"
    ),
    selector.SelectOptionDict(value=ENTITY_TYPE_LIGHT, label="Luz (Light)"),
    selector.SelectOptionDict(value=ENTITY_TYPE_BUTTON, label="Botón suelto (Button)"),
]

LIGHT_MODE_OPTIONS = [
    selector.SelectOptionDict(
        value=LIGHT_MODE_TOGGLE, label="Un solo botón (toggle on/off)"
    ),
    selector.SelectOptionDict(
        value=LIGHT_MODE_ON_OFF, label="Dos botones (on y off separados)"
    ),
]


def _method_selector():
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[NATIVE, GENERIC], translation_key="transmission_method"
        )
    )


def _unique_custom_key(name: str, taken: set[str]) -> str:
    """Build a unique custom_<slug> key for a button name."""
    base = f"custom_{slugify(name)}" if slugify(name) else "custom"
    key = base
    suffix = 2
    while key in taken:
        key = f"{base}_{suffix}"
        suffix += 1
    return key


def _sub_key_prefix(name: str, taken: set[str]) -> str:
    """Build a unique sub-entity key prefix from the entity name."""
    base = slugify(name) or "entity"
    key = base
    suffix = 2
    while key in taken or any(existing.startswith(f"{key}_") for existing in taken):
        key = f"{base}_{suffix}"
        suffix += 1
    return key


def _build_queue(
    entity_type: str,
    *,
    speed_count: int = 0,
    has_on: bool = False,
    has_stop: bool = False,
    light_mode: str = LIGHT_MODE_TOGGLE,
    customs: list[dict] | None = None,
    key_prefix: str = "",
) -> list[str]:
    """Return the ordered list of command keys to learn for an entity."""

    def pk(cmd: str) -> str:
        return f"{key_prefix}_{cmd}" if key_prefix else cmd

    queue: list[str] = []
    if entity_type == ENTITY_TYPE_FAN:
        queue.append(pk(CMD_OFF))
        queue += [pk(f"speed_{i}") for i in range(1, speed_count + 1)]
        if has_on:
            queue.append(pk(CMD_ON))
    elif entity_type == ENTITY_TYPE_COVER:
        queue.append(pk(CMD_OPEN))
        queue.append(pk(CMD_CLOSE))
        if has_stop:
            queue.append(pk(CMD_STOP))
    elif entity_type == ENTITY_TYPE_LIGHT:
        if light_mode == LIGHT_MODE_TOGGLE:
            queue.append(pk(CMD_LIGHT))
        else:
            queue.append(pk(CMD_ON))
            queue.append(pk(CMD_OFF))
    elif entity_type == ENTITY_TYPE_BUTTON and key_prefix:
        queue.append(key_prefix)
    queue += [c["key"] for c in customs or []]
    return queue


class _LearnFlowMixin:
    """Shared two-phase learning steps for both the config and options flows."""

    _device: Any
    _current_key: str | None
    _task: Any
    _pending: dict[str, Any] | None
    _learn_error: str | None
    _commands: dict[str, Any]
    _transmitter: str
    _frequency: int
    _custom_names: dict[str, str]
    _speed_count: int
    _entity_type: str

    _settings: dict[str, Any]
    _detected: float | None = None
    _learner_id: str | None = None

    @callback
    def async_remove(self) -> None:
        """Core cancels progress tasks. Also release a paused sweep."""
        release_learner(self._device, self)
        super().async_remove()

    async def async_step_remote(self, user_input=None) -> ConfigFlowResult:
        """Ask only if more than one remote belongs to the transmitter."""
        self._settings[CONF_REMOTE] = None
        if self._settings[CONF_METHOD] == GENERIC:
            return await self._after_route()
        choices = associated_remotes(self.hass, self._transmitter)
        if not choices:
            return self.async_abort(reason="no_remote")
        if len(choices) > 1:
            if not user_input or user_input[CONF_REMOTE] not in choices:
                return self.async_show_form(
                    step_id="remote",
                    data_schema=probatio.Schema(
                        {
                            probatio.Required(CONF_REMOTE): selector.SelectSelector(
                                selector.SelectSelectorConfig(options=choices)
                            )
                        }
                    ),
                )
            self._settings[CONF_REMOTE] = user_input[CONF_REMOTE]
        return await self._after_route()

    async def async_step_learner(self, user_input=None) -> ConfigFlowResult:
        devices = find_rf_devices(self.hass)
        if not devices:
            return self.async_abort(reason="no_rf_device")
        if user_input and user_input["learner"] in devices:
            self._learner_id = user_input["learner"]
            return await self.async_step_learn()
        return self.async_show_form(
            step_id="learner",
            data_schema=probatio.Schema(
                {
                    probatio.Required("learner"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=key, label=f"{d.name} ({d.mac_address})"
                                )
                                for key, d in devices.items()
                            ]
                        )
                    )
                }
            ),
        )

    async def async_step_manual(self, user_input=None) -> ConfigFlowResult:
        """Allow generic transmitters without any Broadlink installation."""
        errors = {}
        if user_input:
            try:
                pulses = [
                    int(v) for v in re.split(r"[,\s]+", user_input["timings"].strip())
                ]
                if any(t * (-1 if i % 2 else 1) <= 0 for i, t in enumerate(pulses)):
                    raise ValueError
            except ValueError:
                errors["base"] = "invalid_timings"
            else:
                self._pending = {"timings": pulses, "length": len(pulses), "repeat": 0}
                return await self.async_step_learn_result()
        return self.async_show_form(
            step_id="manual",
            description_placeholders={"button": self._label(self._current_key)},
            errors=errors,
            data_schema=probatio.Schema(
                {probatio.Required("timings"): selector.TextSelector()}
            ),
        )

    def _label(self, key: str | None) -> str:
        """Human-friendly label for a command key."""
        if key is None:
            return ""
        # Strip key_prefix if present
        bare = (
            key.split("_", 1)[1]
            if "_" in key
            and not key.startswith("speed_")
            and not key.startswith("custom_")
            else key
        )
        if bare == CMD_OFF or key == CMD_OFF:
            return "Apagar (Off)"
        if bare == CMD_ON or key == CMD_ON:
            return "Encender (On)"
        if bare == CMD_LIGHT or key == CMD_LIGHT:
            return "Luz (Light toggle)"
        if bare == CMD_OPEN or key == CMD_OPEN:
            return "Abrir (Open)"
        if bare == CMD_CLOSE or key == CMD_CLOSE:
            return "Cerrar (Close)"
        if bare == CMD_STOP or key == CMD_STOP:
            return "Stop"
        if key.startswith("speed_") or bare.startswith("speed_"):
            raw = key if key.startswith("speed_") else bare
            number = raw.removeprefix("speed_")
            total = self._speed_count
            hint = ""
            if number == "1":
                hint = " (mínima)"
            elif number == str(total):
                hint = " (máxima)"
            return f"Velocidad {number} de {total}{hint}"
        return self._custom_names.get(key, key)

    def _reset_learn_state(self) -> None:
        """Reset per-button learning state."""
        self._task = None
        self._pending = None
        self._detected = None
        self._learn_error = None

    async def _async_after_confirm(self) -> ConfigFlowResult:
        """Called after a code is kept. Implemented by the concrete flow."""
        raise NotImplementedError

    async def async_step_learn(self, user_input=None) -> ConfigFlowResult:
        """Learn a button - either direct capture or the two-phase sweep."""
        label = self._label(self._current_key)

        if self._task is None:
            devices = find_rf_devices(self.hass)
            tx = er.async_get(self.hass).async_get(self._transmitter)
            if tx and tx.platform == BROADLINK_DOMAIN:
                self._learner_id = tx.config_entry_id
            elif self._learner_id is None:
                if not devices:
                    return await self.async_step_manual()
                if len(devices) > 1:
                    return await self.async_step_learner()
                (self._learner_id,) = devices
            self._device = devices.get(self._learner_id)
            if self._device is None:
                return self.async_abort(reason="no_rf_device")

        if self._settings.get(CONF_DIRECT, False):
            # Direct capture: listen at the chosen frequency, single press.
            if self._task is None:
                self._task = self.hass.async_create_task(
                    async_capture_packet(self._device, self._frequency / 1_000_000)
                )
                return self.async_show_progress(
                    step_id="learn",
                    progress_action="press",
                    description_placeholders={
                        "button": label,
                        "frequency": f"{self._frequency / 1_000_000:g}",
                    },
                    progress_task=self._task,
                )
            try:
                self._pending = await self._task
                self._learn_error = None
            except Exception as err:  # noqa: BLE001 - surface any capture failure
                self._learn_error = str(err) or type(err).__name__
                self._task = None
                return self.async_show_progress_done(next_step_id="learn_error")
            self._task = None
            return self.async_show_progress_done(next_step_id="learn_result")

        # Sweep flow, phase 1: hold the button while the carrier is found.
        if self._task is None:
            self._task = self.hass.async_create_task(
                async_sweep_frequency(self._device, owner=self)
            )
            return self.async_show_progress(
                step_id="learn",
                progress_action="sweep",
                description_placeholders={"button": label},
                progress_task=self._task,
            )
        try:
            self._detected = await self._task
        except Exception as err:  # noqa: BLE001 - surface any capture failure
            self._learn_error = str(err) or type(err).__name__
            self._task = None
            return self.async_show_progress_done(next_step_id="learn_error")
        self._task = None
        return self.async_show_progress_done(next_step_id="learn_press")

    async def async_step_learn_press(self, user_input=None) -> ConfigFlowResult:
        """Sweep flow, between phases: release and press again."""
        label = self._label(self._current_key)
        if user_input is not None:
            self._task = self.hass.async_create_task(
                async_capture_packet(self._device, self._detected, owner=self)
            )
            return self.async_show_progress(
                step_id="learn_capture",
                progress_action="capture",
                description_placeholders={"button": label},
                progress_task=self._task,
            )
        return self.async_show_form(
            step_id="learn_press",
            data_schema=probatio.Schema({}),
            description_placeholders={"button": label},
        )

    async def async_step_learn_capture(self, user_input=None) -> ConfigFlowResult:
        """Sweep flow, phase 2 done: store the captured code (or report failure)."""
        try:
            self._pending = await self._task
            if self._detected:
                self._pending["detected_frequency_hz"] = round(
                    self._detected * 1_000_000
                )
            self._learn_error = None
        except Exception as err:  # noqa: BLE001 - surface any capture failure
            self._learn_error = str(err) or type(err).__name__
            self._task = None
            return self.async_show_progress_done(next_step_id="learn_error")
        self._task = None
        return self.async_show_progress_done(next_step_id="learn_result")

    async def async_step_learn_result(self, user_input=None) -> ConfigFlowResult:
        """Offer to test, keep, or retry the just-learned code."""
        return self.async_show_menu(
            step_id="learn_result",
            menu_options=["confirm", "test", "retry"],
            description_placeholders={
                "button": self._label(self._current_key),
                "pulses": str(self._pending["length"] if self._pending else 0),
            },
        )

    async def async_step_confirm(self, user_input=None) -> ConfigFlowResult:
        """Store the learned code and continue."""
        assert self._pending is not None
        self._commands[self._current_key] = {
            k: v for k, v in self._pending.items() if k != "length"
        }
        return await self._async_after_confirm()

    async def async_step_test(self, user_input=None) -> ConfigFlowResult:
        """Transmit the just-learned code so the user can verify it."""
        if self._pending is not None:
            try:
                await async_send_stored(self.hass, self._settings, self._pending)
            except (HomeAssistantError, OSError) as err:
                return self.async_show_form(
                    step_id="test_failed",
                    data_schema=probatio.Schema({}),
                    description_placeholders={"error": str(err)},
                )
        return await self.async_step_learn_result()

    async def async_step_test_failed(self, user_input=None):
        return await self.async_step_learn_result()

    async def async_step_retry(self, user_input=None) -> ConfigFlowResult:
        """Re-learn the current button the same way."""
        self._reset_learn_state()
        return await self.async_step_learn()

    async def async_step_retry_direct(self, user_input=None) -> ConfigFlowResult:
        """Switch to direct capture (no sweep) and re-learn the current button."""
        self._settings[CONF_DIRECT] = True
        return await self.async_step_retry()

    async def async_step_learn_error(self, user_input=None) -> ConfigFlowResult:
        """Retry the current button with either learning method."""
        alternate = "retry_sweep" if self._settings.get(CONF_DIRECT) else "retry_direct"
        return self.async_show_menu(
            step_id="learn_error",
            menu_options=["retry", alternate],
            description_placeholders={
                "button": self._label(self._current_key),
                "error": self._learn_error or "",
            },
        )

    async def async_step_retry_sweep(self, user_input=None) -> ConfigFlowResult:
        """Return to carrier discovery without changing replay settings."""
        self._settings[CONF_DIRECT] = False
        return await self.async_step_retry()


# ---------------------------------------------------------------------------
# Config flow
# ---------------------------------------------------------------------------
class RfFanConfigFlow(_LearnFlowMixin, ConfigFlow, domain=DOMAIN):
    """Two-screen setup wizard + button-learning for an RF device."""

    VERSION = 2
    MINOR_VERSION = ENTRY_MINOR_VERSION

    def __init__(self) -> None:
        """Initialise wizard state."""
        self._data: dict[str, Any] = {}
        self._commands: dict[str, Any] = {}
        self._customs: list[dict[str, str]] = []
        self._custom_names: dict[str, str] = {}
        self._queue: list[str] = []
        self._current_key: str | None = None
        self._device: Any = None
        self._task: Any = None
        self._pending: dict[str, Any] | None = None
        self._learn_error: str | None = None
        self._speed_count: int = 0
        self._transmitter: str = ""
        self._frequency: int = DEFAULT_FREQUENCY
        self._entity_type: str = ENTITY_TYPE_FAN
        self._has_on: bool = False
        self._has_stop: bool = False
        self._light_mode: str = LIGHT_MODE_TOGGLE

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        """Return the options flow (re-learn / add buttons)."""
        return RfFanOptionsFlow()

    # ------------------------------------------------------------------
    # Screen 1: name + entity type + transmitter + frequency
    # ------------------------------------------------------------------
    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        """Collect the device's name, transmitter and type."""
        if user_input is not None:
            self._entity_type = user_input[CONF_ENTITY_TYPE]
            self._transmitter = user_input[CONF_TRANSMITTER]
            self._frequency = int(user_input[CONF_FREQUENCY])
            self._data = {
                CONF_NAME: user_input[CONF_NAME],
                CONF_ENTITY_TYPE: self._entity_type,
                CONF_TRANSMITTER: self._transmitter,
                CONF_FREQUENCY: self._frequency,
            }
            self._settings = self._data
            self._settings[CONF_METHOD] = user_input[CONF_METHOD]
            return await self.async_step_remote()

        schema = probatio.Schema(
            {
                probatio.Required(CONF_NAME): selector.TextSelector(),
                probatio.Required(
                    CONF_ENTITY_TYPE, default=ENTITY_TYPE_FAN
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=ENTITY_TYPE_OPTIONS)
                ),
                probatio.Required(CONF_METHOD): _method_selector(),
                probatio.Required(CONF_TRANSMITTER): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        filter={
                            "domain": "radio_frequency",
                            "device_class": "transmitter",
                        }
                    )
                ),
                probatio.Required(
                    CONF_FREQUENCY, default=str(DEFAULT_FREQUENCY)
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=FREQ_OPTIONS)
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    # ------------------------------------------------------------------
    # Screen 2: entity-type-specific options
    # ------------------------------------------------------------------
    async def _after_route(self):
        return await self.async_step_entity_options()

    async def async_step_entity_options(self, user_input=None) -> ConfigFlowResult:
        entity_type = self._entity_type

        if user_input is not None:
            if entity_type == ENTITY_TYPE_FAN:
                self._speed_count = int(user_input[CONF_SPEED_COUNT])
                self._has_on = user_input.get(CONF_HAS_ON, False)
                self._data.update(
                    {
                        CONF_SPEED_COUNT: self._speed_count,
                        CONF_HAS_ON: self._has_on,
                    }
                )
            elif entity_type == ENTITY_TYPE_COVER:
                self._has_stop = user_input.get(CONF_HAS_STOP, False)
                self._data[CONF_HAS_STOP] = self._has_stop
            elif entity_type == ENTITY_TYPE_LIGHT:
                self._light_mode = user_input.get(CONF_LIGHT_MODE, LIGHT_MODE_TOGGLE)
                self._data[CONF_LIGHT_MODE] = self._light_mode
            elif entity_type == ENTITY_TYPE_BUTTON:
                name = self._data[CONF_NAME]
                key = _unique_custom_key(name, set())
                self._customs = [{"key": key, "name": name}]
                self._custom_names = {key: name}

            self._data[CONF_DIRECT] = user_input.get(CONF_DIRECT, False)
            self._data[CONF_CLEAN] = user_input.get(CONF_CLEAN, False)

            self._queue = _build_queue(
                entity_type,
                speed_count=self._speed_count,
                has_on=self._has_on,
                has_stop=self._has_stop,
                light_mode=self._light_mode,
                customs=self._customs,
            )
            return await self.async_step_next()

        # Build the schema depending on entity type
        fields: dict = {}
        if entity_type == ENTITY_TYPE_FAN:
            fields[probatio.Required(CONF_SPEED_COUNT, default=3)] = (
                selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=10, step=1, mode=selector.NumberSelectorMode.BOX
                    )
                )
            )
            fields[probatio.Required(CONF_HAS_ON, default=False)] = (
                selector.BooleanSelector()
            )
        elif entity_type == ENTITY_TYPE_COVER:
            fields[probatio.Required(CONF_HAS_STOP, default=True)] = (
                selector.BooleanSelector()
            )
        elif entity_type == ENTITY_TYPE_LIGHT:
            fields[probatio.Required(CONF_LIGHT_MODE, default=LIGHT_MODE_TOGGLE)] = (
                selector.SelectSelector(
                    selector.SelectSelectorConfig(options=LIGHT_MODE_OPTIONS)
                )
            )
        fields[probatio.Required(CONF_DIRECT, default=False)] = (
            selector.BooleanSelector()
        )
        if self._settings[CONF_METHOD] == GENERIC:
            fields[probatio.Required(CONF_CLEAN, default=False)] = (
                selector.BooleanSelector()
            )
        return self.async_show_form(
            step_id="entity_options",
            data_schema=probatio.Schema(fields),
            description_placeholders={"entity_type": entity_type},
        )

    async def async_step_next(self, user_input=None) -> ConfigFlowResult:
        """Advance to the next button to learn, or finish."""
        if not self._queue:
            return self.async_create_entry(
                title=self._data[CONF_NAME],
                data={
                    **self._data,
                    CONF_COMMANDS: self._commands,
                    CONF_CUSTOMS: self._customs,
                    CONF_SUB_ENTITIES: [],
                },
            )
        self._current_key = self._queue.pop(0)
        self._reset_learn_state()
        return await self.async_step_learn()

    async def _async_after_confirm(self) -> ConfigFlowResult:
        """Continue learning the queued buttons."""
        return await self.async_step_next()


# ---------------------------------------------------------------------------
# Options flow
# ---------------------------------------------------------------------------
class RfFanOptionsFlow(_LearnFlowMixin, OptionsFlow):
    """Re-learn existing buttons or add new sub-entities after setup."""

    def __init__(self) -> None:
        """Initialise options state (config entry is read lazily)."""
        self._commands: dict[str, Any] | None = None
        self._customs: list[dict[str, str]] = []
        self._custom_names: dict[str, str] = {}
        self._sub_entities: list[dict[str, Any]] = []
        self._transmitter: str = ""
        self._frequency: int = DEFAULT_FREQUENCY
        self._speed_count: int = 0
        self._device: Any = None
        self._current_key: str | None = None
        self._task: Any = None
        self._pending: dict[str, Any] | None = None
        self._learn_error: str | None = None
        self._entity_type: str = ENTITY_TYPE_FAN
        # State for add-entity wizard
        self._adding_entity_type: str = ENTITY_TYPE_BUTTON
        self._adding_name: str = ""
        self._adding_key_prefix: str = ""
        self._adding_queue: list[str] = []

    def _load_entry(self) -> None:
        entry = self.config_entry
        self._settings = {
            key: entry.data[key]
            for key in (
                CONF_FREQUENCY,
                CONF_DIRECT,
                CONF_CLEAN,
                CONF_METHOD,
                CONF_OVERRIDE,
                CONF_REMOTE,
                CONF_TRANSMITTER,
            )
            if key in entry.data
        }
        self._settings.setdefault(CONF_FREQUENCY, DEFAULT_FREQUENCY)
        self._commands = dict(entry.data[CONF_COMMANDS])
        self._customs = [dict(c) for c in entry.data.get(CONF_CUSTOMS, [])]
        self._custom_names = {
            c["key"]: c.get("name") or c["key"] for c in self._customs if c.get("key")
        }
        self._sub_entities = [dict(s) for s in entry.data.get(CONF_SUB_ENTITIES, [])]
        self._transmitter = entry.data[CONF_TRANSMITTER]
        self._frequency = entry.data.get(CONF_FREQUENCY, DEFAULT_FREQUENCY)
        self._speed_count = entry.data.get(CONF_SPEED_COUNT, 0)
        self._entity_type = entry.data.get(CONF_ENTITY_TYPE, ENTITY_TYPE_FAN)

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        """Show the main configure menu."""
        if self._commands is None:
            self._load_entry()

        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "transmission",
                "test_saved",
                "relearn",
                "add_entity",
                "finish",
            ],
        )

    async def _after_route(self):
        return await self.async_step_init()

    async def async_step_transmission(self, user_input=None):
        errors = {}
        if user_input:
            if user_input[CONF_METHOD] == NATIVE and (
                user_input.get(CONF_CLEAN, False) or user_input[CONF_OVERRIDE]
            ):
                errors["base"] = "native_transform"
            else:
                self._settings.update(user_input)
                self._frequency = self._settings[CONF_FREQUENCY] = int(
                    user_input[CONF_FREQUENCY]
                )
                self._transmitter = user_input[CONF_TRANSMITTER]
                self._learner_id = None
                return await self.async_step_remote()
        return self.async_show_form(
            step_id="transmission",
            errors=errors,
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_TRANSMITTER, default=self._transmitter
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            filter={
                                "domain": "radio_frequency",
                                "device_class": "transmitter",
                            }
                        )
                    ),
                    probatio.Required(
                        CONF_METHOD, default=self._settings[CONF_METHOD]
                    ): _method_selector(),
                    probatio.Required(
                        CONF_FREQUENCY, default=self._frequency
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1,
                            max=1000000000,
                            step=1,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    probatio.Required(
                        CONF_DIRECT, default=self._settings.get(CONF_DIRECT, False)
                    ): selector.BooleanSelector(),
                    probatio.Required(
                        CONF_CLEAN, default=self._settings.get(CONF_CLEAN, False)
                    ): selector.BooleanSelector(),
                    probatio.Required(
                        CONF_OVERRIDE, default=self._settings.get(CONF_OVERRIDE, False)
                    ): selector.BooleanSelector(),
                }
            ),
        )

    async def async_step_test_saved(self, user_input=None):
        errors = {}
        if user_input:
            try:
                await async_send_stored(
                    self.hass, self._settings, self._commands[user_input["button"]]
                )
            except (HomeAssistantError, OSError) as err:
                _LOGGER.error("Test failed: %s", err)
                errors["base"] = "test_failed"
            else:
                return await self.async_step_init()
        return self.async_show_form(
            step_id="test_saved",
            errors=errors,
            data_schema=probatio.Schema(
                {
                    probatio.Required("button"): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=list(self._commands))
                    )
                }
            ),
        )

    # ------------------------------------------------------------------
    # Re-learn an existing button
    # ------------------------------------------------------------------
    async def async_step_relearn(self, user_input=None) -> ConfigFlowResult:
        """Pick an existing button to re-learn."""
        if user_input is not None:
            if CONF_DIRECT in user_input:
                self._settings[CONF_DIRECT] = user_input[CONF_DIRECT]
            self._current_key = user_input["button"]
            self._reset_learn_state()
            return await self.async_step_learn()
        options = [
            selector.SelectOptionDict(value=key, label=self._label(key))
            for key in self._commands
        ]
        fields: dict = {
            probatio.Required("button"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=options)
            )
        }
        if find_rf_devices(self.hass):
            fields[
                probatio.Required(
                    CONF_DIRECT, default=self._settings.get(CONF_DIRECT, False)
                )
            ] = selector.BooleanSelector()
        return self.async_show_form(
            step_id="relearn",
            data_schema=probatio.Schema(fields),
            description_placeholders={"frequency": f"{self._frequency / 1_000_000:g}"},
        )

    # ------------------------------------------------------------------
    # Add a new sub-entity (screen A: type + name)
    # ------------------------------------------------------------------
    async def async_step_add_entity(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            self._adding_entity_type = user_input[CONF_ENTITY_TYPE]
            self._adding_name = (user_input.get(CONF_NAME) or "").strip()
            if not self._adding_name:
                return await self.async_step_init()
            if self._adding_entity_type == ENTITY_TYPE_BUTTON:
                # Buttons need no type-specific options; go straight to learning
                return await self.async_step_add_entity_options({})
            return await self.async_step_add_entity_options()

        schema = probatio.Schema(
            {
                probatio.Required(
                    CONF_ENTITY_TYPE, default=ENTITY_TYPE_BUTTON
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=ENTITY_TYPE_OPTIONS)
                ),
                probatio.Required(CONF_NAME): selector.TextSelector(),
            }
        )
        return self.async_show_form(step_id="add_entity", data_schema=schema)

    # ------------------------------------------------------------------
    # Add a new sub-entity (screen B: type-specific options)
    # ------------------------------------------------------------------
    async def async_step_add_entity_options(self, user_input=None) -> ConfigFlowResult:
        entity_type = self._adding_entity_type

        if user_input is not None:
            # Build a unique key_prefix
            taken_prefixes = {s["key_prefix"] for s in self._sub_entities} | set(
                self._commands
            )
            self._adding_key_prefix = _sub_key_prefix(self._adding_name, taken_prefixes)

            speed_count = 0
            has_on = False
            has_stop = False
            light_mode = LIGHT_MODE_TOGGLE

            if entity_type == ENTITY_TYPE_FAN:
                speed_count = int(user_input.get(CONF_SPEED_COUNT, 3))
                has_on = user_input.get(CONF_HAS_ON, False)
            elif entity_type == ENTITY_TYPE_COVER:
                has_stop = user_input.get(CONF_HAS_STOP, True)
            elif entity_type == ENTITY_TYPE_LIGHT:
                light_mode = user_input.get(CONF_LIGHT_MODE, LIGHT_MODE_TOGGLE)

            # Register the sub-entity
            self._sub_entities.append(
                {
                    "entity_type": entity_type,
                    "name": self._adding_name,
                    "key_prefix": self._adding_key_prefix,
                    "speed_count": speed_count,
                    "has_on": has_on,
                    "has_stop": has_stop,
                    "light_mode": light_mode,
                }
            )
            # Friendly label for the learn screen
            self._custom_names[self._adding_key_prefix] = self._adding_name

            # Build and enqueue the learning queue for this sub-entity
            self._adding_queue = _build_queue(
                entity_type,
                speed_count=speed_count,
                has_on=has_on,
                has_stop=has_stop,
                light_mode=light_mode,
                key_prefix=self._adding_key_prefix,
            )
            # Update speed_count context for label formatting if it's a fan
            if entity_type == ENTITY_TYPE_FAN:
                self._speed_count = speed_count
            return await self.async_step_add_entity_learn()

        # Build schema
        fields: dict = {}
        if entity_type == ENTITY_TYPE_FAN:
            fields[probatio.Required(CONF_SPEED_COUNT, default=3)] = (
                selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=10, step=1, mode=selector.NumberSelectorMode.BOX
                    )
                )
            )
            fields[probatio.Required(CONF_HAS_ON, default=False)] = (
                selector.BooleanSelector()
            )
        elif entity_type == ENTITY_TYPE_COVER:
            fields[probatio.Required(CONF_HAS_STOP, default=True)] = (
                selector.BooleanSelector()
            )
        elif entity_type == ENTITY_TYPE_LIGHT:
            fields[probatio.Required(CONF_LIGHT_MODE, default=LIGHT_MODE_TOGGLE)] = (
                selector.SelectSelector(
                    selector.SelectSelectorConfig(options=LIGHT_MODE_OPTIONS)
                )
            )
        return self.async_show_form(
            step_id="add_entity_options",
            data_schema=probatio.Schema(fields),
            description_placeholders={
                "entity_type": entity_type,
                "name": self._adding_name,
            },
        )

    async def async_step_add_entity_learn(self, user_input=None) -> ConfigFlowResult:
        """Dequeue the next button for the new sub-entity."""
        if not self._adding_queue:
            return await self.async_step_init()
        self._current_key = self._adding_queue.pop(0)
        self._reset_learn_state()
        return await self.async_step_learn()

    async def _async_after_confirm(self) -> ConfigFlowResult:
        """After each code is kept: continue the adding queue, or back to menu."""
        if self._adding_queue:
            return await self.async_step_add_entity_learn()
        return await self.async_step_init()

    # ------------------------------------------------------------------
    # Finish: persist changes
    # ------------------------------------------------------------------
    async def async_step_finish(self, user_input=None) -> ConfigFlowResult:
        """Persist the updated commands and reload the entry."""
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={
                **self.config_entry.data,
                **self._settings,
                CONF_COMMANDS: self._commands,
                CONF_CUSTOMS: self._customs,
                CONF_SUB_ENTITIES: self._sub_entities,
            },
        )
        return self.async_create_entry(title="", data={})
