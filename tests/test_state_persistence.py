"""EDG 1.1.2 offline tests for event-driven reports and read failures."""
import unittest
from unittest.mock import patch

from test_lock import (
    FakeApi, FakeHass, LockReading, ScriptedApi, SHADOW,
    TICKET, OPERATE, _shadow, _ticket, lock_module, tuya_api_module,
)


class StatePersistenceTests(unittest.IsolatedAsyncioTestCase):
    def make_lock(self, api):
        entity = lock_module.TuyaSmartLock(api, 'device', 'Test', 3)
        entity.hass = FakeHass()
        return entity

    async def test_report_survives_five_minutes_and_hours_of_idle(self):
        report = _shadow(automatic_lock=(True, 0), lock_motor_state=(False, 1000000))
        api = ScriptedApi({SHADOW: [report] * 4})
        entity = self.make_lock(api)
        for now in (1001, 1300, 1301, 4600):
            with self.subTest(now=now), patch.object(tuya_api_module.time, 'time', return_value=now):
                await entity.async_update()
                self.assertTrue(entity._attr_is_locked)
                self.assertTrue(entity._attr_available)
                self.assertEqual(entity.extra_state_attributes['last_reported_state'], 'locked')
                self.assertEqual(entity.extra_state_attributes['last_reported_at'], '1970-01-01T00:16:40+00:00')
                self.assertIsNotNone(entity.extra_state_attributes['last_successful_read'])
        self.assertEqual(len(api.calls), 4)

    async def test_old_startup_report_is_last_report_not_auto_lock_inference(self):
        api = ScriptedApi({SHADOW: [_shadow(automatic_lock=(True, 0), lock_motor_state=(True, 1000))]})
        with patch.object(tuya_api_module.time, 'time', return_value=1000000):
            report = await api.async_read_lock_state('device')
        self.assertTrue(report.unlocked)
        self.assertTrue(report.reported)
        self.assertEqual(report.reported_at, 1)

    async def test_command_reports_during_response_are_not_discarded(self):
        api = ScriptedApi({
            TICKET: [_ticket()],
            OPERATE: [{'success': True, 'result': True, 't': 1005000}],
            SHADOW: [_shadow(lock_motor_state=(False, 999000)),
                     _shadow(lock_motor_state=(True, 1002000)),
                     _shadow(lock_motor_state=(False, 1004000)),
                     _shadow(lock_motor_state=(False, 1004000))],
        })
        entity = self.make_lock(api)
        with patch.object(tuya_api_module.time, 'time', return_value=1000):
            await entity.async_update()
            self.assertTrue(entity._attr_is_locked)
            await entity.async_unlock()
            self.assertIsNone(entity._attr_is_locked)
        with patch.object(tuya_api_module.time, 'time', return_value=1006):
            await entity.hass.scheduled[0]['callback'](None)
            self.assertFalse(entity._attr_is_locked)
            await entity.hass.scheduled[1]['callback'](None)
            self.assertTrue(entity._attr_is_locked)
        with patch.object(tuya_api_module.time, 'time', return_value=1400):
            await entity.async_update()
            self.assertTrue(entity._attr_is_locked)
        self.assertEqual([x[1] for x in api.calls if x[0] == 'POST'], [TICKET, OPERATE])

    async def test_command_does_not_reuse_old_report_even_after_clock_rollback(self):
        api = ScriptedApi({SHADOW: [_shadow(lock_motor_state=(False, 1000000)),
                                  _shadow(lock_motor_state=(False, 1000000)),
                                  _shadow(lock_motor_state=(True, 1002000))]})
        with patch.object(tuya_api_module.time, 'time', return_value=1001):
            self.assertIs(await api.async_get_lock_state('device'), False)
        with patch.object(tuya_api_module.time, 'time', return_value=999):
            api._record_attempt('device')
        with patch.object(tuya_api_module.time, 'time', return_value=1003):
            self.assertIsNone(await api.async_get_lock_state('device'))
            self.assertIs(await api.async_get_lock_state('device'), True)

    async def test_three_failed_reads_and_recovery(self):
        api = FakeApi(LockReading(False, True, True, 1000))
        entity = self.make_lock(api)
        await entity.async_update()
        before = entity.extra_state_attributes.copy()
        for n in range(1, 4):
            api.state = ConnectionError('sensitive value that should never be logged')
            with self.assertLogs(lock_module._LOGGER, level='WARNING') as logs:
                await entity.async_update()
            self.assertNotIn('sensitive value', ' '.join(logs.output))
            self.assertIsNone(entity._attr_is_locked)
            self.assertEqual(entity._attr_available, n < 3)
            attrs = entity.extra_state_attributes
            self.assertEqual(attrs['consecutive_read_failures'], n)
            self.assertEqual(attrs['last_successful_read'], before['last_successful_read'])
            self.assertEqual(attrs['last_reported_state'], 'locked')
            self.assertEqual(attrs['last_read_status'], 'read_failed')
        api.state = LockReading(True, True, True, 1001)
        await entity.async_update()
        self.assertTrue(entity._attr_available)
        self.assertFalse(entity._attr_is_locked)
        self.assertEqual(entity.extra_state_attributes['consecutive_read_failures'], 0)
        self.assertEqual(entity.extra_state_attributes['last_reported_state'], 'unlocked')

    async def test_usable_connection_but_missing_report_remains_unknown(self):
        api = FakeApi(LockReading(False, True, True, 1000))
        entity = self.make_lock(api)
        await entity.async_update()
        api.state = None
        await entity.async_update()
        api.state = LockReading(None, auto_lock=True)
        await entity.async_update()
        self.assertTrue(entity._attr_available)
        self.assertIsNone(entity._attr_is_locked)
        self.assertEqual(entity.extra_state_attributes['consecutive_read_failures'], 0)
        self.assertEqual(entity.extra_state_attributes['last_read_status'], 'no_usable_report')
        self.assertEqual(entity.extra_state_attributes['last_reported_state'], 'locked')

    async def test_startup_offline_stays_unavailable(self):
        entity = self.make_lock(FakeApi(None))
        await entity.async_update()
        self.assertFalse(entity._attr_available)
        self.assertIsNone(entity.extra_state_attributes['last_reported_state'])
        self.assertIsNone(entity.extra_state_attributes['last_successful_read'])

    async def test_verification_publishes_diagnostics_even_if_state_is_unchanged(self):
        entity = self.make_lock(FakeApi(False))
        await entity.async_update()
        await entity._async_verify_after_auto_lock(None)
        self.assertEqual(entity.state_writes, 1)
