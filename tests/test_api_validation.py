"""Offline regression tests for defensive API parsing and discovery."""
import unittest
from unittest.mock import AsyncMock, patch

from test_discovery import api_module, FakeApi, LOCK, _page


class ApiValidationTests(unittest.IsolatedAsyncioTestCase):
    def make_api(self, *responses):
        api = api_module.TuyaCloudApi('id', 'secret')
        api._request = AsyncMock(side_effect=responses)
        return api

    async def test_invalid_device_path_is_rejected_before_ticket(self):
        api = self.make_api()
        for value in ('../other', 'id?x=1', 'id/other', '', None, 'id%2fother'):
            with self.subTest(value=value), self.assertRaises(ConnectionError):
                await api.async_unlock(value)
        api._request.assert_not_awaited()

    async def test_remote_unlock_api_failure_is_not_enabled(self):
        api = self.make_api({'success': False})
        with self.assertRaises(ConnectionError):
            await api.async_check_remote_unlock('device')

    async def test_remote_unlock_requires_boolean(self):
        for value in ('false', 1, None):
            with self.subTest(value=value):
                api = self.make_api({'success': True, 'result': [{'remote_unlock_type': 'remoteUnlockWithoutPwd', 'open': value}]})
                with self.assertRaises(ConnectionError):
                    await api.async_check_remote_unlock('device')

    async def test_remote_unlock_valid_boolean(self):
        for value in (True, False):
            api = self.make_api({'success': True, 'result': [{'remote_unlock_type': 'remoteUnlockWithoutPwd', 'open': value}]})
            self.assertIs(await api.async_check_remote_unlock('device'), value)

    async def test_duplicate_remote_unlock_setting_rejected(self):
        entry = {'remote_unlock_type': 'remoteUnlockWithoutPwd', 'open': True}
        api = self.make_api({'success': True, 'result': [entry, entry]})
        with self.assertRaises(ConnectionError):
            await api.async_check_remote_unlock('device')

    async def test_malformed_ticket_never_sends_operate(self):
        for result in (None, {}, {'ticket_id': ''}, {'ticket_id': 3}):
            api = self.make_api({'success': True, 'result': result})
            with self.assertRaises(ConnectionError):
                await api.async_unlock('device')
            api._request.assert_awaited_once()

    async def test_generic_api_failure_never_falls_back(self):
        for failure in ({'success': False, 'code': 500}, {'success': False, 'msg': 'timeout'}, {'success': False, 'code': 1106}):
            api = self.make_api({'success': True, 'result': {'ticket_id': 'T'}}, failure)
            self.assertFalse(await api.async_unlock('device'))
            self.assertEqual(api._request.await_count, 2)

    async def test_duplicate_shadow_property_is_unknown(self):
        prop = {'code': 'lock_motor_state', 'value': False, 'time': 1000000}
        api = self.make_api({'success': True, 'result': {'properties': [prop, {'code': 'lock_motor_state', 'value': True}]}})
        with patch.object(api_module.time, 'time', return_value=1000):
            self.assertIsNone((await api.async_read_lock_state('device')).unlocked)

    async def test_malformed_auto_lock_value_is_unknown(self):
        api = self.make_api({'success': True, 'result': [{'code': 'auto_lock_time', 'value': True}]})
        self.assertIsNone(await api.async_get_auto_lock_time('device'))

    async def test_repeated_discovery_cursor_stops(self):
        fake = FakeApi([_page([LOCK], 'KEY', True), _page([LOCK], 'KEY', True)])
        with self.assertRaises(ConnectionError):
            await fake.api.async_discover_devices()
        self.assertEqual(len(fake.paths), 2)

    async def test_discovery_page_limit(self):
        fake = FakeApi([_page([LOCK], 'KEY1', True), _page([LOCK], 'KEY2', True)])
        with patch.object(api_module, '_MAX_DISCOVERY_PAGES', 2):
            with self.assertRaises(ConnectionError):
                await fake.api.async_discover_devices()
        self.assertEqual(len(fake.paths), 2)

    async def test_cursor_escapes_query_delimiters(self):
        fake = FakeApi([_page([LOCK], 'a&size=1', True), _page([])])
        await fake.api.async_discover_devices()
        self.assertIn('last_row_key=a%26size%3D1&size=100', fake.paths[1])

    async def test_discovery_deduplicates_and_skips_invalid_devices(self):
        fake = FakeApi([_page([LOCK, LOCK, None, {'category': 'ms'}, {'category': 'ms', 'id': '../bad'}])])
        self.assertEqual([d['id'] for d in await fake.api.async_discover_devices()], [LOCK['id']])

    async def test_discovery_rejects_malformed_result(self):
        fake = FakeApi([{'success': True, 'result': 'bad'}])
        with self.assertRaises(ConnectionError):
            await fake.api.async_discover_devices()
