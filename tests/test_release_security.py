"""Offline regression tests for EDG 1.1.0; no real cloud or HA calls."""
import asyncio
import json
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from test_discovery import api_module
from test_lock import lock_module


class ReleaseSecurityTests(unittest.IsolatedAsyncioTestCase):
    def make_api(self, *responses):
        api = api_module.TuyaCloudApi('test-id', 'test-secret')
        api._request = AsyncMock(side_effect=responses)
        return api

    async def test_commands_require_explicit_boolean_result(self):
        for method in ('async_lock', 'async_unlock'):
            for result in ({}, {'result': None}, {'result': False}, {'result': 1}, {'result': 'true'}, {'result': []}):
                with self.subTest(method=method, result=result):
                    api = self.make_api({'success': True, 'result': {'ticket_id': 'T'}}, {'success': True, **result})
                    self.assertFalse(await getattr(api, method)('device'))
                    self.assertEqual(api._request.await_count, 2)
                    self.assertNotIn('device', api._last_command_at)

    async def test_alternate_command_requires_boolean_result(self):
        ticket = {'success': True, 'result': {'ticket_id': 'T'}}
        for result in (None, 1, 'true', {}):
            with self.subTest(result=result):
                api = self.make_api(ticket, {'success': False, 'msg': 'not support this device'}, ticket, {'success': True, 'result': result})
                self.assertFalse(await api.async_unlock('device'))
                self.assertEqual(api._request.await_count, 4)
                self.assertNotIn('device', api._last_command_at)

    async def test_concurrent_reads_share_token_refresh(self):
        api = api_module.TuyaCloudApi('id', 'secret')
        async def token_response(*args):
            await asyncio.sleep(0)
            return {'success': True, 'result': {'access_token': 'token', 'expire_time': 3600}}
        api._send_http = AsyncMock(side_effect=token_response)
        await asyncio.gather(*(api._ensure_token() for _ in range(10)))
        api._send_http.assert_awaited_once()
        self.assertEqual(api._token, 'token')

    async def test_reject_invalid_header_token(self):
        for token in ('x\r\ny', 'with space', '\u2603', 'x' * 4097):
            with self.subTest(token_length=len(token)):
                api = api_module.TuyaCloudApi('id', 'secret')
                api._send_http = AsyncMock(return_value={'success': True, 'result': {'access_token': token, 'expire_time': 3600}})
                with self.assertRaises(ConnectionError):
                    await api._ensure_token()
                self.assertIsNone(api._token)

    @staticmethod
    def shadow(timestamp, unlocked):
        return {'success': True, 'result': {'properties': [{'code': 'lock_motor_state', 'value': unlocked, 'time': timestamp * 1000}]}}

    async def test_older_shadow_report_does_not_restore_locked_state(self):
        api = self.make_api(self.shadow(999, True), self.shadow(998, False), self.shadow(999, True))
        with patch.object(api_module.time, 'time', return_value=1000):
            self.assertIs(await api.async_get_lock_state('device'), True)
            self.assertIsNone(await api.async_get_lock_state('device'))
            self.assertIs(await api.async_get_lock_state('device'), True)

    async def test_conflicting_same_timestamp_remains_unknown_until_new_report(self):
        api = self.make_api(self.shadow(998, False), self.shadow(998, True), self.shadow(998, False), self.shadow(999, True))
        with patch.object(api_module.time, 'time', return_value=1000):
            self.assertIs(await api.async_get_lock_state('device'), False)
            self.assertIsNone(await api.async_get_lock_state('device'))
            self.assertIsNone(await api.async_get_lock_state('device'))
            self.assertIs(await api.async_get_lock_state('device'), True)

    async def test_malformed_shadow_error_code_does_not_crash(self):
        api = self.make_api({'success': False, 'code': []}, {'success': True, 'result': []})
        self.assertIsNone(await api.async_get_lock_state('device'))
        self.assertFalse(api._shadow_unsupported)

    async def test_optional_delay_failure_does_not_prevent_entity_setup(self):
        api = SimpleNamespace(async_get_auto_lock_time=AsyncMock(side_effect=ConnectionError('offline')))
        hass = SimpleNamespace(data={lock_module.DOMAIN: {'entry': {'api': api, 'entry_data': {lock_module.CONF_DEVICE_ID: 'device', lock_module.CONF_DEVICE_NAME: 'Test'}}}})
        added = []
        await lock_module.async_setup_entry(hass, SimpleNamespace(entry_id='entry'), lambda entities, refresh: added.extend(entities))
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]._auto_lock_time, lock_module.DEFAULT_AUTO_LOCK_DELAY)
        self.assertIsNone(added[0]._attr_is_locked)
        self.assertFalse(added[0]._attr_available)


class PackageSecurityTests(unittest.TestCase):
    root = Path(__file__).resolve().parents[1]

    def test_manifest_and_hacs_metadata(self):
        manifest = json.loads((self.root / 'custom_components/tuya_smart_lock/manifest.json').read_text())
        self.assertEqual(manifest['domain'], 'tuya_smart_lock')
        self.assertEqual(manifest['requirements'], ['pulsar-client==3.13.0'])
        self.assertEqual(manifest['version'], '1.2.0')
        self.assertTrue(manifest['config_flow'])
        self.assertIsInstance(json.loads((self.root / 'hacs.json').read_text())['name'], str)

    def test_active_workflow_refs_are_full_shas(self):
        workflows = list((self.root / '.github/workflows').glob('*.y*ml'))
        self.assertTrue(workflows)
        for workflow in workflows:
            content = workflow.read_text()
            self.assertNotIn('pull_request_target:', content)
            for ref in re.findall(r'\buses:\s*[\"\']?([^\s\"\'#]+)', content):
                self.assertRegex(ref, r'^[\w.-]+/[\w./-]+@[0-9a-f]{40}$')
