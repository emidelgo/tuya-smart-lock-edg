"""Regression tests for Tuya Smart Lock state verification."""

import asyncio
import importlib.util
from unittest.mock import AsyncMock, patch
import sys
import types
import unittest
from pathlib import Path


def _install_home_assistant_stubs() -> None:
    aiohttp = types.ModuleType("aiohttp")

    class ClientError(Exception):
        pass

    setattr(aiohttp, "ClientError", ClientError)
    sys.modules["aiohttp"] = aiohttp

    modules = {
        name: types.ModuleType(name)
        for name in (
            "homeassistant",
            "homeassistant.components",
            "homeassistant.components.lock",
            "homeassistant.config_entries",
            "homeassistant.core",
            "homeassistant.exceptions",
            "homeassistant.helpers",
            "homeassistant.helpers.entity_platform",
            "homeassistant.helpers.event",
        )
    }

    class LockEntity:
        def async_write_ha_state(self):
            self.state_writes = getattr(self, "state_writes", 0) + 1

        async def async_will_remove_from_hass(self):
            self.base_remove_called = True

        async def async_added_to_hass(self):
            self.base_added_called = True

    def async_call_later(hass, delay, callback):
        scheduled = {"delay": delay, "callback": callback, "cancelled": False}
        hass.scheduled.append(scheduled)

        def cancel():
            scheduled["cancelled"] = True

        return cancel

    setattr(modules["homeassistant.components.lock"], "LockEntity", LockEntity)
    setattr(modules["homeassistant.config_entries"], "ConfigEntry", object)
    setattr(modules["homeassistant.core"], "HomeAssistant", object)
    setattr(modules["homeassistant.exceptions"], "HomeAssistantError", RuntimeError)
    setattr(modules["homeassistant.helpers.entity_platform"], "AddEntitiesCallback", object)
    setattr(modules["homeassistant.helpers.event"], "async_call_later", async_call_later)
    sys.modules.update(modules)


def _load_lock_module():
    package_name = "custom_components.tuya_smart_lock"
    root = Path(__file__).parents[1] / "custom_components" / "tuya_smart_lock"
    package = types.ModuleType(package_name)
    package.__path__ = [str(root)]
    sys.modules[package_name] = package

    for name in ("const", "tuya_api", "lock"):
        spec = importlib.util.spec_from_file_location(f"{package_name}.{name}", root / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return sys.modules[f"{package_name}.lock"]


_install_home_assistant_stubs()
lock_module = _load_lock_module()
tuya_api_module = sys.modules["custom_components.tuya_smart_lock.tuya_api"]
LockReading = tuya_api_module.LockReading


class FakeApi:
    def __init__(self, state):
        self.state = state
        self.state_calls = 0

    async def async_unlock(self, _device_id):
        return True

    async def async_lock(self, _device_id):
        return True

    async def async_get_auto_lock_time(self, _device_id):
        return 3

    async def async_read_lock_state(self, _device_id):
        self.state_calls += 1
        if isinstance(self.state, Exception):
            raise self.state
        if self.state is None or isinstance(self.state, LockReading):
            return self.state
        return LockReading(unlocked=self.state, reported=True)


class FakeHass:
    def __init__(self):
        self.scheduled = []


class TuyaSmartLockVerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_setup_requests_initial_cloud_refresh_before_add(self):
        api = FakeApi(False)
        entry = types.SimpleNamespace(entry_id="entry")
        hass = types.SimpleNamespace(
            data={
                lock_module.DOMAIN: {
                    "entry": {
                        "api": api,
                        "entry_data": {
                            lock_module.CONF_DEVICE_ID: "device",
                            lock_module.CONF_DEVICE_NAME: "Portillon",
                        },
                    }
                }
            }
        )
        added = []

        def add_entities(entities, update_before_add=False):
            added.append((entities, update_before_add))

        await lock_module.async_setup_entry(hass, entry, add_entities)

        self.assertEqual(len(added), 1)
        self.assertTrue(added[0][1])

    def make_lock(self, state):
        entity = lock_module.TuyaSmartLock(FakeApi(state), "device", "Portillon", 3)
        entity.hass = FakeHass()
        return entity

    async def test_initial_state_is_unavailable_until_cloud_refresh(self):
        entity = self.make_lock(False)

        self.assertFalse(entity._attr_available)
        self.assertIsNone(entity._attr_is_locked)

    async def test_cloud_refresh_makes_entity_available_with_real_state(self):
        entity = self.make_lock(False)

        await entity.async_update()

        self.assertTrue(entity._attr_available)
        self.assertTrue(entity._attr_is_locked)

    async def test_verification_uses_real_locked_state(self):
        entity = self.make_lock(False)
        entity._attr_is_locked = False
        await entity._async_verify_after_auto_lock(None)
        self.assertTrue(entity._attr_is_locked)
        self.assertEqual(entity._api.state_calls, 1)

    async def test_verification_clears_state_when_cloud_read_fails(self):
        entity = self.make_lock(None)
        entity._attr_is_locked = False
        await entity._async_verify_after_auto_lock(None)
        self.assertIsNone(entity._attr_is_locked)
        self.assertEqual(entity._api.state_calls, 1)

    async def test_verification_clears_state_when_cloud_read_raises(self):
        entity = self.make_lock(ConnectionError("offline"))
        entity._attr_is_locked = False
        await entity._async_verify_after_auto_lock(None)
        self.assertIsNone(entity._attr_is_locked)
        self.assertEqual(entity._api.state_calls, 1)

    async def test_lock_success_waits_for_real_state_verification(self):
        entity = self.make_lock(False)
        entity._attr_available = True
        entity._attr_is_locked = False

        await entity.async_lock()

        self.assertTrue(entity._attr_available)
        self.assertIsNone(entity._attr_is_locked)
        self.assertEqual(len(entity.hass.scheduled), 1)
        self.assertEqual(entity.hass.scheduled[0]["delay"], 1)

    async def test_unlock_schedules_early_verification_with_polling(self):
        entity = self.make_lock(False)
        await entity.async_unlock()
        self.assertTrue(entity._attr_should_poll)
        self.assertEqual(len(entity.hass.scheduled), 1)
        scheduled = entity.hass.scheduled[0]
        self.assertEqual(scheduled["delay"], 1)
        self.assertTrue(callable(scheduled["callback"]))

    async def test_transport_failure_clears_command_flags_and_verifies(self):
        for command, flag in (("lock", "locking"), ("unlock", "unlocking")):
            with self.subTest(command=command):
                entity = self.make_lock(False)
                await entity.async_update()
                setattr(entity._api, f"async_{command}", AsyncMock(side_effect=ConnectionError("offline")))
                with self.assertRaises(ConnectionError):
                    await getattr(entity, f"async_{command}")()
                self.assertFalse(getattr(entity, f"_attr_is_{flag}"))
                self.assertFalse(entity._attr_available)
                self.assertIsNone(entity._attr_is_locked)
                self.assertEqual(entity.hass.scheduled[-1]["delay"], lock_module.STATE_RETRY_DELAY)

    async def test_repeated_unlock_replaces_pending_verification(self):
        entity = self.make_lock(False)
        await entity.async_unlock()
        first = entity.hass.scheduled[0]
        await entity.async_unlock()
        self.assertTrue(first["cancelled"])
        self.assertEqual(len(entity.hass.scheduled), 2)
        self.assertFalse(entity.hass.scheduled[1]["cancelled"])

    async def test_entity_removal_cancels_pending_verification(self):
        entity = self.make_lock(False)
        await entity.async_unlock()
        scheduled = entity.hass.scheduled[0]
        await entity.async_will_remove_from_hass()
        self.assertTrue(scheduled["cancelled"])
        self.assertTrue(entity.base_remove_called)

    async def test_failed_verification_retries_then_reports_unknown(self):
        entity = self.make_lock(None)
        await entity.async_unlock()
        offsets = [1, 3, 4, 7, 13]
        delays = [offsets[0]] + [b - a for a, b in zip(offsets, offsets[1:])]
        for index, delay in enumerate(delays):
            scheduled = entity.hass.scheduled[index]
            self.assertEqual(scheduled["delay"], delay)
            await scheduled["callback"](None)
            self.assertIsNone(entity._attr_is_locked)
        self.assertFalse(entity._attr_available)
        self.assertEqual(len(entity.hass.scheduled), len(delays))
        self.assertEqual(entity._api.state_calls, len(delays))

    async def test_failed_lock_verification_stays_unavailable_until_recovery(self):
        entity = self.make_lock(None)
        entity._attr_available = True
        await entity.async_lock()
        self.assertIsNone(entity._attr_is_locked)

        for _ in range(lock_module.MAX_FOLLOW_UP_READS + 1):
            await entity._async_verify_after_auto_lock(None)

        self.assertFalse(entity._attr_available)
        self.assertIsNone(entity._attr_is_locked)

    async def test_reported_unlock_with_auto_lock_is_read_again(self):
        entity = self.make_lock(LockReading(unlocked=True, reported=True, auto_lock=True))
        await entity.async_unlock()

        await entity.hass.scheduled[0]["callback"](None)
        self.assertFalse(entity._attr_is_locked)
        self.assertEqual(entity.hass.scheduled[-1]["delay"], 2)
        await entity.hass.scheduled[1]["callback"](None)
        self.assertFalse(entity._attr_is_locked)
        self.assertEqual(entity.hass.scheduled[-1]["delay"], 1)

        entity._api.state = LockReading(unlocked=False, reported=True, auto_lock=True)
        scheduled_before = len(entity.hass.scheduled)
        await entity.hass.scheduled[2]["callback"](None)
        self.assertTrue(entity._attr_is_locked)
        self.assertEqual(len(entity.hass.scheduled), scheduled_before)

    async def test_reported_unlock_follow_up_reads_are_bounded(self):
        entity = self.make_lock(LockReading(unlocked=True, reported=True, auto_lock=True))
        entity._api.async_unlock = AsyncMock(return_value=True)
        entity._api.async_lock = AsyncMock(return_value=True)
        await entity.async_unlock()

        for index in range(5):
            await entity.hass.scheduled[index]["callback"](None)
        self.assertEqual(len(entity.hass.scheduled), 5)
        self.assertFalse(entity._attr_is_locked)
        entity._api.async_unlock.assert_awaited_once()
        entity._api.async_lock.assert_not_awaited()

    async def test_missing_auto_lock_flag_does_not_skip_post_window_read(self):
        entity = self.make_lock(LockReading(unlocked=True, reported=True, auto_lock=False))
        await entity.async_unlock()
        await entity.hass.scheduled[0]["callback"](None)
        self.assertEqual(len(entity.hass.scheduled), 2)
        self.assertFalse(entity._attr_is_locked)

    async def test_early_locked_report_does_not_skip_auto_lock_window(self):
        entity = self.make_lock(False)
        await entity.async_unlock()
        await entity.hass.scheduled[0]["callback"](None)
        self.assertTrue(entity._attr_is_locked)
        self.assertEqual(len(entity.hass.scheduled), 2)
        await entity.hass.scheduled[1]["callback"](None)
        self.assertEqual(len(entity.hass.scheduled), 3)
        await entity.hass.scheduled[2]["callback"](None)
        self.assertEqual(len(entity.hass.scheduled), 3)

    async def test_long_auto_lock_delay_keeps_post_window_check(self):
        entity = self.make_lock(False)
        entity._auto_lock_time = 20
        await entity.async_unlock()
        for index in range(3):
            await entity.hass.scheduled[index]["callback"](None)
        self.assertEqual([x["delay"] for x in entity.hass.scheduled], [1, 2, 4, 14])
        await entity.hass.scheduled[3]["callback"](None)
        self.assertEqual(len(entity.hass.scheduled), 4)

    async def test_lock_report_stops_fast_checks(self):
        entity = self.make_lock(False)
        await entity.async_lock()
        await entity.hass.scheduled[0]["callback"](None)
        self.assertTrue(entity._attr_is_locked)
        self.assertEqual(len(entity.hass.scheduled), 1)

    async def test_lock_still_unlocked_gets_bounded_fast_reads(self):
        entity = self.make_lock(True)
        await entity.async_lock()
        for index in range(4):
            await entity.hass.scheduled[index]["callback"](None)
        self.assertEqual([x["delay"] for x in entity.hass.scheduled], [1, 2, 4, 8])
        self.assertFalse(entity._attr_is_locked)

    async def test_zero_auto_lock_delay_has_positive_unique_offsets(self):
        entity = self.make_lock(None)
        entity._auto_lock_time = 0
        await entity.async_unlock()
        for index in range(5):
            await entity.hass.scheduled[index]["callback"](None)
        self.assertEqual([x["delay"] for x in entity.hass.scheduled], [1, 2, 1, 3, 3])
        self.assertIsNone(entity._attr_is_locked)

    async def test_unreported_locked_does_not_end_burst(self):
        entity = self.make_lock(LockReading(unlocked=False, reported=False, auto_lock=True))
        await entity.async_unlock()
        for index in range(5):
            await entity.hass.scheduled[index]["callback"](None)
            self.assertIsNone(entity._attr_is_locked)
        self.assertEqual(len(entity.hass.scheduled), 5)

    async def test_running_fast_read_cannot_replace_new_command_schedule(self):
        entity = self.make_lock(False)
        await entity.async_unlock()
        started, release = asyncio.Event(), asyncio.Event()
        async def hold(_device):
            started.set()
            await release.wait()
            return LockReading(unlocked=False, reported=True)
        entity._api.async_read_lock_state = hold
        old = asyncio.create_task(entity.hass.scheduled[0]["callback"](None))
        await started.wait()
        try:
            await entity.async_lock()
            current = entity.hass.scheduled[-1]
        finally:
            release.set()
            await old
        self.assertEqual(len(entity.hass.scheduled), 2)
        self.assertFalse(current["cancelled"])
        self.assertIsNone(entity._attr_is_locked)

    async def test_poll_interval_is_thirty_seconds(self):
        self.assertEqual(lock_module.SCAN_INTERVAL.total_seconds(), 30)

    async def test_added_unavailable_entity_retries_initial_read(self):
        entity = self.make_lock(None)
        await entity.async_update()
        await entity.async_added_to_hass()
        self.assertTrue(entity.base_added_called)
        self.assertEqual(len(entity.hass.scheduled), 1)
        self.assertEqual(entity.hass.scheduled[0]["delay"], lock_module.STATE_RETRY_DELAY)

    async def test_added_available_entity_does_not_schedule_read(self):
        entity = self.make_lock(False)
        await entity.async_update()
        await entity.async_added_to_hass()
        self.assertEqual(entity.hass.scheduled, [])

    async def test_unreported_boolean_is_not_a_confirmed_state(self):
        entity = self.make_lock(LockReading(unlocked=False))
        await entity.async_update()
        self.assertIsNone(entity._attr_is_locked)
        self.assertTrue(entity._attr_available)

    async def test_poll_clears_previous_state_then_recovers(self):
        entity = self.make_lock(False)
        await entity.async_update()
        self.assertTrue(entity._attr_is_locked)
        entity._api.state = None
        await entity.async_update()
        self.assertIsNone(entity._attr_is_locked)
        self.assertTrue(entity._attr_available)
        entity._api.state = True
        await entity.async_update()
        self.assertFalse(entity._attr_is_locked)
        self.assertTrue(entity._attr_available)

    async def test_concurrent_commands_rejected_not_queued(self):
        entity = self.make_lock(False)
        started, release = asyncio.Event(), asyncio.Event()
        async def hold(_device):
            started.set()
            await release.wait()
            return True
        entity._api.async_unlock = AsyncMock(side_effect=hold)
        entity._api.async_lock = AsyncMock(return_value=True)
        task = asyncio.create_task(entity.async_unlock())
        await started.wait()
        try:
            for command in (entity.async_unlock, entity.async_lock):
                with self.assertRaisesRegex(RuntimeError, "Another lock command"):
                    await command()
            entity._api.async_unlock.assert_awaited_once()
            entity._api.async_lock.assert_not_awaited()
        finally:
            release.set()
            await task
        self.assertIsNone(entity._attr_is_locked)

    async def test_pre_command_read_cannot_overwrite_unknown_state(self):
        entity = self.make_lock(False)
        started, release = asyncio.Event(), asyncio.Event()
        async def hold(_device):
            started.set()
            await release.wait()
            return LockReading(unlocked=False, reported=True)
        entity._api.async_read_lock_state = hold
        task = asyncio.create_task(entity.async_update())
        await started.wait()
        await entity.async_unlock()
        release.set()
        await task
        self.assertIsNone(entity._attr_is_locked)

    async def test_cancelled_callback_cannot_override_new_command(self):
        entity = self.make_lock(False)
        await entity.async_unlock()
        old = entity.hass.scheduled[0]["callback"]
        await entity.async_lock()
        await old(None)
        self.assertIsNone(entity._attr_is_locked)
        self.assertEqual(entity._api.state_calls, 0)

    async def test_command_refusal_surfaces_error_without_optimistic_state(self):
        entity = self.make_lock(False)
        await entity.async_update()
        entity._api.async_unlock = AsyncMock(return_value=False)
        with self.assertRaisesRegex(RuntimeError, "did not confirm"):
            await entity.async_unlock()
        self.assertIsNone(entity._attr_is_locked)
        self.assertFalse(entity._attr_is_unlocking)
        self.assertEqual(entity.hass.scheduled[-1]["delay"], lock_module.STATE_RETRY_DELAY)

    async def test_cancelled_command_clears_flags_and_remains_unknown(self):
        entity = self.make_lock(False)
        await entity.async_update()
        entity._api.async_unlock = AsyncMock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            await entity.async_unlock()
        self.assertIsNone(entity._attr_is_locked)
        self.assertFalse(entity._attr_is_unlocking)
        self.assertEqual(entity.hass.scheduled[-1]["delay"], lock_module.STATE_RETRY_DELAY)

    async def test_removal_during_read_discards_result(self):
        entity = self.make_lock(False)
        started, release = asyncio.Event(), asyncio.Event()
        async def hold(_device):
            started.set()
            await release.wait()
            return LockReading(unlocked=False, reported=True)
        entity._api.async_read_lock_state = hold
        task = asyncio.create_task(entity.async_update())
        await started.wait()
        await entity.async_will_remove_from_hass()
        release.set()
        await task
        self.assertIsNone(entity._attr_is_locked)
        self.assertFalse(entity._attr_available)



class StatusApi(tuya_api_module.TuyaCloudApi):
    def __init__(self, response):
        tuya_api_module.TuyaCloudApi.__init__(self, "id", "secret", "eu")
        self.response = response
        self.paths = []

    async def _request(self, method, path, body=None):
        self.paths.append((method, path))
        return self.response


class ScriptedApi(tuya_api_module.TuyaCloudApi):
    """Answers each request from a per-path queue of canned responses."""

    def __init__(self, responses):
        tuya_api_module.TuyaCloudApi.__init__(self, "id", "secret", "eu")
        self.responses = {path: list(answers) for path, answers in responses.items()}
        self.calls = []

    async def _request(self, method, path, body=None):
        self.calls.append((method, path, body))
        # Ignore the query string so discovery tests survive pagination parameters.
        answers = self.responses.get(path.split("?", 1)[0])
        if not answers:
            raise AssertionError(f"unexpected request {method} {path}")
        return answers.pop(0)


TICKET = "/v1.0/devices/device/door-lock/password-ticket"
OPERATE = "/v1.0/smart-lock/devices/device/password-free/door-operate"
OPEN_DOOR = "/v1.0/devices/device/door-lock/password-free/open-door"
STATUS = "/v1.0/iot-03/devices/device/status"
SHADOW = "/v2.0/cloud/thing/device/shadow/properties"


def _ticket(ticket_id="T1"):
    return {"success": True, "result": {"ticket_id": ticket_id}, "t": 1_000_000}


def _shadow(**datapoints):
    """Datapoints as (value, report time in ms)."""
    return {
        "success": True,
        "result": {
            "properties": [
                {"code": code, "value": value, "time": report_ms}
                for code, (value, report_ms) in datapoints.items()
            ]
        },
    }


def _status(**datapoints):
    return {
        "success": True,
        "result": [{"code": code, "value": value} for code, value in datapoints.items()],
    }


class TuyaCloudApiLockStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_auto_lock_enabled_with_frozen_motor_is_unknown(self):
        api = StatusApi(_status(automatic_lock=True, lock_motor_state=True))
        self.assertIsNone(await api.async_get_lock_state("device"))
        self.assertEqual(api.paths, [("GET", SHADOW), ("GET", STATUS)])

    async def test_untimestamped_motor_is_unknown_regardless_of_auto_lock(self):
        for motor in (True, False):
            for auto_lock in (True, False):
                api = StatusApi(_status(automatic_lock=auto_lock, lock_motor_state=motor))
                self.assertIsNone(await api.async_get_lock_state("device"))

    async def test_missing_auto_lock_untimestamped_motor_is_unknown(self):
        api = StatusApi(_status(lock_motor_state=True))
        self.assertIsNone(await api.async_get_lock_state("device"))

    async def test_no_state_datapoints_is_unknown(self):
        api = StatusApi(_status(battery_state="high"))
        self.assertIsNone(await api.async_get_lock_state("device"))

    async def test_failed_status_is_unknown(self):
        api = StatusApi({"success": False, "msg": "permission deny"})
        self.assertIsNone(await api.async_get_lock_state("device"))

    async def test_unlock_then_auto_lock_without_report_stays_unknown(self):
        api = StatusApi(_status(automatic_lock=True, lock_motor_state=True))
        api.async_unlock = FakeApi(False).async_unlock
        entity = lock_module.TuyaSmartLock(api, "device", "Portillon", 5)
        entity.hass = FakeHass()
        await entity.async_unlock()
        self.assertIsNone(entity._attr_is_locked)
        self.assertEqual(entity.hass.scheduled[0]["delay"], 1)
        await entity._async_verify_after_auto_lock(None)
        self.assertIsNone(entity._attr_is_locked)
        self.assertTrue(entity._attr_available)


class TuyaCloudApiCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_unlock_uses_door_operate_and_records_server_time(self):
        api = ScriptedApi({TICKET: [_ticket()], OPERATE: [{"success": True, "result": True, "t": 1_700_000_000_000}]})
        self.assertTrue(await api.async_unlock("device"))
        self.assertEqual([c[1] for c in api.calls], [TICKET, OPERATE])
        self.assertEqual(api.calls[1][2], {"ticket_id": "T1", "open": True})
        self.assertEqual(api._last_command_at["device"], 1_700_000_000)

    async def test_unlock_falls_back_to_password_free_open_door(self):
        api = ScriptedApi({
            TICKET: [_ticket("T1"), _ticket("T2")],
            OPERATE: [{"success": False, "msg": "not support this device"}],
            OPEN_DOOR: [{"success": True, "result": True, "t": 1_700_000_000_000}],
        })
        self.assertTrue(await api.async_unlock("device"))
        self.assertEqual([c[1] for c in api.calls], [TICKET, OPERATE, TICKET, OPEN_DOOR])
        self.assertEqual(api.calls[3][2], {"ticket_id": "T2"})
        self.assertIn("device", api._last_command_at)

    async def test_unlock_fails_when_both_endpoints_refuse(self):
        api = ScriptedApi({
            TICKET: [_ticket("T1"), _ticket("T2")],
            OPERATE: [{"success": False, "msg": "not support this device"}],
            OPEN_DOOR: [{"success": False, "msg": "not support this device"}],
        })
        self.assertFalse(await api.async_unlock("device"))
        self.assertNotIn("device", api._last_command_at)

    async def test_unlock_fails_without_ticket(self):
        api = ScriptedApi({TICKET: [{"success": False, "msg": "permission deny"}]})
        self.assertFalse(await api.async_unlock("device"))
        self.assertEqual(len(api.calls), 1)

    async def test_lock_does_not_use_unlock_fallback(self):
        api = ScriptedApi({TICKET: [_ticket()], OPERATE: [{"success": False, "msg": "not support"}]})
        self.assertFalse(await api.async_lock("device"))
        self.assertEqual([c[1] for c in api.calls], [TICKET, OPERATE])
        self.assertEqual(api.calls[1][2], {"ticket_id": "T1", "open": False})

    async def test_contradictory_acceptance_does_not_retry_unlock(self):
        api = ScriptedApi({TICKET: [_ticket()], OPERATE: [{"success": True, "result": False}]})
        self.assertFalse(await api.async_unlock("device"))
        self.assertEqual([c[1] for c in api.calls], [TICKET, OPERATE])

    async def test_transport_failure_records_attempt_before_returning(self):
        api = ScriptedApi({TICKET: [_ticket()]})
        original = api._request
        async def request(method, path, body=None):
            if path == OPERATE:
                raise ConnectionError("timeout")
            return await original(method, path, body)
        api._request = request
        with patch.object(tuya_api_module.time, "time", return_value=1234.0):
            with self.assertRaises(ConnectionError):
                await api.async_unlock("device")
        self.assertEqual(api._last_attempt_at["device"], 1234.0)
        self.assertNotIn("device", api._last_command_at)



class TuyaCloudApiShadowStateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clock = patch.object(tuya_api_module.time, "time", return_value=1100.0)
        clock.start()
        self.addCleanup(clock.stop)

    def make_api(self, shadow_responses, status_responses=()):
        api = ScriptedApi({SHADOW: list(shadow_responses), STATUS: list(status_responses)})
        api._last_command_at["device"] = 1_000.0
        return api

    async def test_motor_state_reported_after_command_is_trusted(self):
        api = self.make_api([_shadow(automatic_lock=(True, 0), lock_motor_state=(True, 1_002_000))])
        reading = await api.async_read_lock_state("device")
        self.assertEqual(reading, LockReading(unlocked=True, reported=True, auto_lock=True, reported_at=1002.0))

    async def test_frozen_motor_state_does_not_infer_auto_lock(self):
        # Real-world case: lock_motor_state stuck at "unlocked" for months.
        api = self.make_api([_shadow(automatic_lock=(True, 0), lock_motor_state=(True, 5_000))])
        reading = await api.async_read_lock_state("device")
        self.assertEqual(reading, LockReading(unlocked=None, reported=False, auto_lock=True))

    async def test_stale_motor_state_without_auto_lock_is_unknown(self):
        api = self.make_api([_shadow(automatic_lock=(False, 0), lock_motor_state=(True, 5_000))])
        reading = await api.async_read_lock_state("device")
        self.assertEqual(reading, LockReading(unlocked=None))

    async def test_unauthorized_shadow_endpoint_falls_back_and_is_not_retried(self):
        api = self.make_api(
            [{"success": False, "code": 1106, "msg": "permission deny"}],
            [_status(automatic_lock=True, lock_motor_state=True), _status(automatic_lock=True)],
        )
        self.assertIsNone((await api.async_read_lock_state("device")).unlocked)
        self.assertTrue(api._shadow_unsupported)
        await api.async_read_lock_state("device")
        self.assertEqual([c[1] for c in api.calls], [SHADOW, STATUS, STATUS])

    async def test_transient_shadow_failure_falls_back_for_this_read_only(self):
        api = self.make_api(
            [{"success": False, "code": 500, "msg": "system error"}],
            [_status(automatic_lock=False, lock_motor_state=False)],
        )
        self.assertIsNone((await api.async_read_lock_state("device")).unlocked)
        self.assertFalse(api._shadow_unsupported)

    async def test_startup_uses_recent_shadow_report(self):
        api = ScriptedApi({SHADOW: [_shadow(automatic_lock=(True, 0), lock_motor_state=(False, 1_099_000))]})
        reading = await api.async_read_lock_state("device")
        self.assertEqual(reading, LockReading(unlocked=False, reported=True, auto_lock=True, reported_at=1099.0))
        self.assertEqual([c[1] for c in api.calls], [SHADOW])

    async def test_startup_future_and_missing_timestamps_are_unknown(self):
        for stamp in (0, -1000, 1_101_000, None, True, float("inf")):
            api = ScriptedApi({SHADOW: [_shadow(lock_motor_state=(False, stamp))]})
            self.assertIsNone((await api.async_read_lock_state("device")).unlocked)

    async def test_report_at_command_time_is_not_confirmation(self):
        api = self.make_api([_shadow(lock_motor_state=(False, 1_000_000))])
        self.assertIsNone((await api.async_read_lock_state("device")).unlocked)

    async def test_uncertain_command_invalidates_pre_attempt_report(self):
        api = self.make_api([_shadow(lock_motor_state=(False, 1_090_000))])
        api._last_attempt_at["device"] = 1095
        self.assertIsNone((await api.async_read_lock_state("device")).unlocked)


class TuyaCloudApiDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_logs_categories_seen(self):
        api = ScriptedApi({
            "/v1.0/iot-01/associated-users/devices": [{
                "success": True,
                "result": {"devices": [
                    {"id": "a", "name": "Plug", "category": "cz"},
                    {"id": "b", "name": "Gate", "category": "jtmspro"},
                ]},
            }],
        })
        api._token = "token"
        api._token_expiry = 10**12
        with self.assertLogs(tuya_api_module._LOGGER, level="DEBUG") as logs:
            devices = await api.async_discover_devices()
        self.assertEqual([d["id"] for d in devices], ["b"])
        self.assertIn("2 device(s)", logs.output[-1])
        self.assertIn("cz, jtmspro", logs.output[-1])


class RegionTests(unittest.TestCase):
    def test_every_config_flow_region_has_an_endpoint(self):
        const = sys.modules["custom_components.tuya_smart_lock.const"]
        source = (Path(__file__).parents[1] / "custom_components" / "tuya_smart_lock" / "config_flow.py").read_text()
        for region in const.API_REGIONS:
            self.assertIn(f'"{region}":', source)
        self.assertEqual(const.API_REGIONS["sg"], "openapi-sg.iotbing.com")


if __name__ == "__main__":
    unittest.main()
