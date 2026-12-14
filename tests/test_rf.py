"""RF Fan regression tests using Core's actual December encoders and entities."""

import asyncio
from base64 import b64encode
from copy import deepcopy
from types import SimpleNamespace as Obj
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

import probatio
from broadlink_async.remote import pulses_to_rm4_rf
from homeassistant.components import radio_frequency
from homeassistant.components.broadlink.radio_frequency import (
    BroadlinkRadioFrequency,
    encode_rf_packet,
)
from homeassistant.components.broadlink.remote import BroadlinkRemote
from homeassistant.components.remote import services
from homeassistant.exceptions import HomeAssistantError

from custom_components.rf_fan import (
    async_migrate_entry,
    button,
    command,
    config_flow,
    cover,
    fan,
    light,
    rf,
    routing,
)
from custom_components.rf_fan.packets import parse_packet

TX = "radio_frequency.b"
SETTINGS = {"transmitter": TX, "frequency": 433920000}
RAW = pulses_to_rm4_rf([305, -609, 305, -12000], 433.42)
ENCODED = b64encode(RAW).decode()


class Packets(TestCase):
    def test_rm4(self):
        packet = parse_packet(RAW + bytes(3))
        self.assertEqual(packet.carrier_hz, 433420000)
        self.assertEqual(packet.timings, [305, -609, 305, -11999])
        self.assertEqual(packet.repeat, 0)
        self.assertEqual(
            parse_packet(
                bytes([0x78]) + RAW[1:4] + (315000).to_bytes(4, "little") + RAW[8:]
            ).carrier_hz,
            315000000,
        )

    def test_legacy(self):
        for kind in (0xB2, 0xB4, 0xD7):
            data = encode_rf_packet(
                type_byte=kind, repeat_count=3, timings_us=[305, -10000]
            )
            decoded = parse_packet(data)
            self.assertEqual(decoded.repeat, 3)
            self.assertEqual(decoded.timings, [305, -9989])
            self.assertIsNone(decoded.carrier_hz)

    def test_bad(self):
        for data in (
            b"",
            RAW[:-1],
            bytes.fromhex("b10002000102"),
            bytes.fromhex("260002000102"),
            bytes.fromhex("b2000000"),
            bytes.fromhex("b2000200000101"),
            bytes.fromhex("b2000300000000"),
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                parse_packet(data)


class Replay(IsolatedAsyncioTestCase):
    def setUp(self):
        self.hass = Mock(data={})
        self.hass.states.get.return_value = Obj(state="unknown")
        self.hass.states.is_state.return_value = True
        self.hass.services.async_call = AsyncMock()
        self.device = Mock(available=True, async_request=AsyncMock())
        self.device.api.type = "RM4PRO"
        entity = BroadlinkRadioFrequency(self.device)
        entity.entity_id = TX
        self.hass.data[radio_frequency.DATA_COMPONENT] = Obj(entities=[entity])
        self.tx = Obj(platform="broadlink", config_entry_id="b", device_id="two")
        self.registry = Mock()
        self.registry.async_get.return_value = self.tx
        self.remote = Obj(
            domain="remote",
            platform="broadlink",
            config_entry_id="b",
            device_id="two",
            entity_id="remote.b",
            disabled=False,
        )
        self.remotes = [
            Obj(
                **{
                    **vars(self.remote),
                    "entity_id": "remote.a",
                    "config_entry_id": "a",
                    "device_id": "one",
                }
            ),
            self.remote,
        ]
        self.registry.entities.get_entries_for_device_id.side_effect = lambda key, _: [
            r for r in self.remotes if r.device_id == key
        ]
        self.model = Obj(model="RM4 pro")
        self.enterContext(
            patch.object(routing.er, "async_get", return_value=self.registry)
        )
        self.enterContext(
            patch.object(
                routing.dr,
                "async_get",
                return_value=Obj(async_get=lambda key: self.model),
            )
        )
        self.generic = self.enterContext(
            patch.object(command, "async_send_command", new_callable=AsyncMock)
        )

    async def send(self, data=None, **options):
        await command.async_send_stored(
            self.hass,
            {**SETTINGS, **options},
            data if data is not None else {"b64": ENCODED},
        )

    async def test_native_service_through_core(self):
        await self.send()
        call = self.hass.services.async_call
        call.assert_awaited_once_with(
            "remote",
            "send_command",
            {"entity_id": "remote.b", "command": "b64:" + ENCODED, "num_repeats": 1},
            blocking=True,
        )
        self.generic.assert_not_awaited()
        component = Mock()
        self.hass.data[services.DATA_COMPONENT] = component
        services.async_setup_services(self.hass)
        schema = next(
            c.args[1]
            for c in component.async_register_entity_service.call_args_list
            if c.args[0] == "send_command"
        )
        args = probatio.Schema(schema)(
            {k: v for k, v in call.await_args.args[2].items() if k != "entity_id"}
        )
        remote = BroadlinkRemote(self.device, Mock(), Mock())
        remote._storage_loaded = True
        await remote.async_send_command(**args)
        self.device.async_request.assert_awaited_once_with(
            self.device.api.send_data, RAW
        )

    async def test_old_entry(self):
        # 433920 kHz => 00 9f 06 00. Old decoder treated both escapes as pulses.
        raw = pulses_to_rm4_rf([305, -609, 305, -12000], 433.92)
        data = {
            "b64": b64encode(raw).decode(),
            "repeat": 192,
            "timings": [
                round(0x9F06 * 32.84),
                -round(0x0A14 * 32.84),
                328,
                -round(394 * 32.84),
            ],
        }
        before = deepcopy(data)
        await self.send(data)
        self.hass.services.async_call.assert_awaited_once()
        await self.send(data, transmission_method="generic_rf")
        cmd = self.generic.await_args.args[2]
        self.assertEqual(cmd.get_raw_timings(), parse_packet(raw).timings)
        self.assertEqual(cmd.repeat_count, 0)
        self.assertEqual(data, before)

    async def test_ambiguous(self):
        self.remotes.append(Obj(**{**vars(self.remote), "entity_id": "remote.other"}))
        await self.send()
        self.generic.assert_awaited_once()
        with self.assertRaises(HomeAssistantError):
            await self.send(
                transmission_method="native_broadlink", remote_entity="remote.a"
            )
        await self.send(remote_entity="remote.other")
        self.assertEqual(
            self.hass.services.async_call.await_args.args[2]["entity_id"],
            "remote.other",
        )

    async def test_incompatible_model(self):
        self.model.model = "RM pro+"
        await self.send()
        self.generic.assert_awaited_once()
        self.hass.services.async_call.assert_not_called()

    async def test_frequencies(self):
        self.tx.platform = "esphome"
        await self.send()
        self.assertEqual(self.generic.await_args.args[2].frequency, 433420000)
        await self.send(override_frequency=True)
        self.assertEqual(self.generic.await_args.args[2].frequency, 433920000)
        await self.send({"timings": [300, -500], "detected_frequency_hz": 315000000})
        self.assertEqual(self.generic.await_args.args[2].frequency, 315000000)
        with self.assertRaises(HomeAssistantError):
            await self.send({"timings": [305]}, frequency=900000000)

    async def test_custom_and_clean(self):
        await self.send({"timings": [330, -660], "b64": ENCODED})
        self.assertEqual(self.generic.await_args.args[2].get_raw_timings(), [330, -660])
        await self.send({"timings": [330, -660, 330, -1600] * 3}, direct_capture=True)
        cmd = self.generic.await_args.args[2]
        self.assertEqual(cmd.get_raw_timings(), [330, -660, 330, -1800])
        self.assertEqual(cmd.repeat_count, 10)
        self.hass.services.async_call.assert_not_called()

    async def test_unavailable_and_errors(self):
        for bad in ({}, {"b64": "invalid!"}, {"timings": [30000]}):
            with self.assertRaises(HomeAssistantError):
                await self.send(bad)
        self.hass.services.async_call.side_effect = HomeAssistantError("ambiguous")
        with self.assertRaises(HomeAssistantError):
            await self.send()
        self.hass.states.is_state.return_value = False
        with self.assertRaises(HomeAssistantError):
            await self.send()
        self.hass.states.get.return_value = Obj(state="unavailable")
        with self.assertRaises(HomeAssistantError):
            await self.send(transmission_method="generic_rf")
        self.hass.services.async_call.assert_awaited_once()
        self.generic.assert_not_awaited()

    async def test_migration_and_entities(self):
        data = {
            **SETTINGS,
            "name": "Bedroom",
            "customs": [{"key": "extra", "name": "Timer"}],
            "has_light": True,
            "sub_entities": [
                {"key_prefix": "blind", "entity_type": "cover", "name": "Blind"}
            ],
            "commands": {
                k: {"timings": [n, -300]}
                for n, k in enumerate(
                    ["speed_2", "light", "blind_open", "extra"], start=100
                )
            },
        }
        entry = Obj(data=data, entry_id="entry", title="Fan", version=1)
        self.hass.config_entries.async_update_entry.side_effect = lambda entry, **kw: (
            vars(entry).update(kw)
        )
        for _ in range(2):
            self.assertTrue(await async_migrate_entry(self.hass, entry))
        self.hass.config_entries.async_update_entry.assert_called_once()
        self.assertEqual(entry.data["commands"], data["commands"])
        for platform, method, args in [
            (fan, "async_set_percentage", (50,)),
            (light, "async_turn_on", ()),
            (cover, "async_open_cover", ()),
            (button, "async_press", ()),
        ]:
            entities = []
            await platform.async_setup_entry(self.hass, entry, entities.extend)
            (entity,) = entities
            entity.hass = self.hass
            with patch.object(type(entity), "async_write_ha_state"):
                await getattr(entity, method)(*args)
            self.assertTrue(entity.unique_id.startswith("entry_"))
        self.assertEqual(
            [c.args[2].get_raw_timings()[0] for c in self.generic.await_args_list],
            [100, 101, 102, 103],
        )

    async def test_manual_flow(self):
        self.tx.platform = "esphome"
        flow = config_flow.RfFanConfigFlow()
        flow.hass = self.hass
        form = await flow.async_step_user()
        inputs = form["data_schema"](
            {"name": "Power", "entity_type": "button", "transmitter": TX}
        )
        await flow.async_step_user(inputs)
        result = await flow.async_step_entity_options({})
        self.assertEqual(result["step_id"], "manual")
        await flow.async_step_manual({"timings": "330,-660"})
        await flow.async_step_test()
        self.generic.assert_awaited_once()
        result = await flow.async_step_confirm()
        self.assertEqual(
            result["data"]["commands"]["custom_power"]["timings"], [330, -660]
        )

    async def test_options(self):
        flow = config_flow.RfFanOptionsFlow()
        flow.hass = self.hass
        flow.handler = "test"
        data = {**SETTINGS, "commands": {"off": {"b64": ENCODED}}}
        self.hass.config_entries.async_get_known_entry.return_value = Obj(data=data)
        await flow.async_step_init()
        form = await flow.async_step_transmission()
        inputs = form["data_schema"]({"transmission_method": "generic_rf"})
        await flow.async_step_transmission(inputs)
        await flow.async_step_test_saved({"button": "off"})
        self.generic.assert_awaited_once()
        await flow.async_step_finish()
        saved = self.hass.config_entries.async_update_entry.call_args.kwargs["data"]
        self.assertEqual(saved["commands"], data["commands"])
        self.assertEqual(saved["transmission_method"], "generic_rf")

    async def test_learning(self):
        self.hass.data["broadlink"] = Obj(devices={"a": Mock(), "b": self.device})
        self.hass.async_create_task = asyncio.create_task
        self.device.async_request.side_effect = [None, (True, 433.42), None, RAW]
        flow = config_flow.RfFanConfigFlow()
        flow.hass = self.hass
        await flow.async_step_user(
            {**SETTINGS, "name": "Power", "entity_type": "button"}
        )
        with patch.object(rf.asyncio, "sleep", new_callable=AsyncMock):
            await flow.async_step_entity_options({})
            await flow.async_step_learn()
            await flow.async_step_learn_press({})
            await flow.async_step_learn_capture()
        result = await flow.async_step_confirm()
        self.assertEqual(
            result["data"]["commands"]["custom_power"]["detected_frequency_hz"],
            433420000,
        )
        self.device.async_request.assert_any_await(
            self.device.api.find_rf_packet, 433.42
        )

    async def test_learning_busy_timeout_cancel(self):
        with (
            patch.object(rf, "LEARNING_TIMEOUT", 0.001),
            self.assertRaises(TimeoutError),
        ):
            await rf.async_sweep_frequency(self.device)
        task = asyncio.create_task(rf.async_sweep_frequency(self.device))
        await asyncio.sleep(0)
        with self.assertRaises(HomeAssistantError):
            await rf.async_capture_packet(self.device)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.device.async_request.assert_awaited_with(
            self.device.api.cancel_sweep_frequency
        )
        self.assertFalse(rf._BUSY)

    async def test_legacy_repeats_are_not_multiplied(self):
        raw = encode_rf_packet(type_byte=0xB2, repeat_count=3, timings_us=[305, -10000])
        encoded = b64encode(raw).decode()
        await self.send(
            {"b64": encoded, "repeat": 3}, transmission_method="native_broadlink"
        )
        self.hass.services.async_call.assert_awaited_once_with(
            "remote",
            "send_command",
            {"entity_id": "remote.b", "command": "b64:" + encoded, "num_repeats": 1},
            blocking=True,
        )

    async def test_actual_generic_encoder(self):
        transmitter = self.hass.data[radio_frequency.DATA_COMPONENT].entities[0]
        self.hass.data[radio_frequency.DATA_COMPONENT].get_entity = lambda _: (
            transmitter
        )
        with (
            patch.object(
                command, "async_send_command", radio_frequency.async_send_command
            ),
            patch.object(type(transmitter), "async_write_ha_state"),
        ):
            await self.send(transmission_method="generic_rf")
        self.device.async_request.assert_awaited_once_with(
            self.device.api.send_data, RAW
        )

    async def test_pause_then_abort(self):
        self.device.async_request.side_effect = [None, (True, 433.42)]
        flow = config_flow.RfFanConfigFlow()
        flow._device = self.device
        with patch.object(rf.asyncio, "sleep", new_callable=AsyncMock):
            await rf.async_sweep_frequency(self.device, owner=flow)
        with self.assertRaises(HomeAssistantError):
            await rf.async_sweep_frequency(self.device)
        flow.async_remove()
        self.assertFalse(rf._RESERVED)

    async def test_explicit_learner_and_paired_remote(self):
        self.remotes.append(Obj(**{**vars(self.remote), "entity_id": "remote.other"}))
        flow = config_flow.RfFanConfigFlow()
        flow.hass = self.hass
        step = await flow.async_step_user(
            {**SETTINGS, "name": "Power", "entity_type": "button"}
        )
        self.assertEqual(step["step_id"], "remote")
        await flow.async_step_remote({"remote_entity": "remote.other"})
        self.assertEqual(flow._settings["remote_entity"], "remote.other")
        self.tx.platform = "esphome"
        self.hass.data["broadlink"] = Obj(devices={"a": Mock(), "b": self.device})
        step = await flow.async_step_entity_options({})
        self.assertEqual(step["step_id"], "learner")

    async def test_unavailable_learner(self):
        self.device.available = False
        with self.assertRaises(HomeAssistantError):
            await rf.async_capture_packet(self.device)
        self.device.async_request.assert_not_awaited()
