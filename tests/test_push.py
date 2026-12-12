"""Synthetic push tests; no project credentials or live broker."""
import asyncio
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import time
import types
import unittest
from unittest.mock import Mock, patch

from test_lock import lock_module, tuya_api_module, FakeHass, LockReading

PUSH_PATH = Path(__file__).parents[1] / 'custom_components/tuya_smart_lock/push.py'
spec = importlib.util.spec_from_file_location('edg_push_test', PUSH_PATH)
push = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = push
spec.loader.exec_module(push)
try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.exceptions import InvalidTag
except ImportError:
    AESGCM = None

SECRET = '0123456789abcdef0123456789abcdef'
DEVICE = 'test-device'


def report(value=True, timestamp=999000, device=DEVICE):
    return {'bizCode': 'devicePropertyMessage', 'bizData': {
        'devId': device, 'dataId': 'synthetic', 'productId': 'synthetic',
        'properties': [{'code': 'lock_motor_state', 'dpId': 47, 'time': timestamp, 'value': value}]
    }, 'ts': timestamp}


def sign(obj):
    text = '||'.join(f'{key}={obj[key]}' for key in sorted(obj) if key != 'sign')
    obj['sign'] = hashlib.md5(f'{text}||{SECRET}'.encode()).hexdigest()
    return json.dumps(obj).encode()


@unittest.skipIf(AESGCM is None, 'cryptography not installed in minimal test environment')
class EncryptionTests(unittest.TestCase):
    def envelope(self):
        nonce = b'123456789012'
        ciphertext = AESGCM(SECRET[8:24].encode()).encrypt(nonce, json.dumps(report()).encode(), None)
        return {'data': base64.b64encode(nonce + ciphertext).decode(), 'encryptVersion': 'v2',
                'protocol': 1000, 'pv': '2.0', 't': 999100}

    def test_roundtrip(self):
        self.assertEqual(push.decode_message(sign(self.envelope()), 'aes_gcm', SECRET), (1000, report()))

    def test_bad_signature(self):
        obj = json.loads(sign(self.envelope()))
        obj['protocol'] = 4
        with self.assertRaises(ValueError):
            push.decode_message(json.dumps(obj).encode(), 'aes_gcm', SECRET)

    def test_gcm_tag_tamper_even_with_valid_signature(self):
        obj = self.envelope()
        raw = bytearray(base64.b64decode(obj['data']))
        raw[-1] ^= 1
        obj['data'] = base64.b64encode(raw).decode()
        with self.assertRaises(InvalidTag):
            push.decode_message(sign(obj), 'aes_gcm', SECRET)

    def test_no_ecb_or_plaintext(self):
        for mode in ('aes_ecb', '', None):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                push.decode_message(sign(self.envelope()), mode, SECRET)
        with self.assertRaises(ValueError):
            push.decode_message(json.dumps(report()).encode(), 'aes_gcm', SECRET)

    def test_duplicate_envelope_key_rejected(self):
        with self.assertRaises(ValueError):
            push.decode_message(b'{"data":"a","data":"b"}', 'aes_gcm', SECRET)


class EventTests(unittest.TestCase):
    def parse(self, data, protocol=1000):
        return push.parse_event(protocol, data, DEVICE, now=1000, connected_at=900)

    def test_unlock_then_auto_lock(self):
        for value in (True, False):
            self.assertIs(self.parse(report(value)).value, value)

    def test_legacy_and_other_device_ignored(self):
        self.assertIsNone(self.parse(report(), 4))
        self.assertIsNone(self.parse(report(device='another')))

    def test_bad_or_old_timestamp_and_nonboolean_ignored(self):
        for timestamp in (True, 899000, 1000001, None, '999000'):
            with self.subTest(timestamp=timestamp):
                self.assertIsNone(self.parse(report(timestamp=timestamp)))
        for value in ('true', 1, None):
            self.assertIsNone(self.parse(report(value)))

    def test_duplicate_motor_fields_rejected(self):
        data = report()
        data['bizData']['properties'] *= 2
        self.assertIsNone(self.parse(data))

    def test_online_offline(self):
        for name, kind in [('deviceOnline', 'online'), ('deviceOffline', 'offline')]:
            event = self.parse({'bizCode': name, 'bizData': {'devId': DEVICE, 'time': 999000}}, 1001)
            self.assertEqual(event.kind, kind)

    def test_settings_cannot_be_used_as_lock_state(self):
        data = report()
        data['bizData']['properties'][0]['code'] = 'automatic_lock'
        self.assertIsNone(self.parse(data))

    def test_transport_uses_tls_and_production_subscription(self):
        client = Mock()
        fake = types.SimpleNamespace(Client=Mock(return_value=client), AuthenticationBasic=Mock(),
                                     ConsumerType=types.SimpleNamespace(Failover=1))
        with patch.dict(sys.modules, {'pulsar': fake}), patch.object(push.ssl, 'get_default_verify_paths', return_value=types.SimpleNamespace(cafile='/ca.pem')):
            push._open_consumer('synthetic', SECRET, 'eu')
        self.assertEqual(fake.Client.call_args.args[0], 'pulsar+ssl://mqe.tuyaeu.com:7285/')
        opts = fake.Client.call_args.kwargs
        self.assertTrue(opts['use_tls'])
        self.assertTrue(opts['tls_validate_hostname'])
        self.assertFalse(opts['tls_allow_insecure_connection'])
        self.assertEqual(client.subscribe.call_args.args, ('persistent://synthetic/out/event', 'synthetic-sub'))
        auth = json.loads(fake.AuthenticationBasic.call_args.kwargs['auth_params_string'])
        self.assertEqual(auth['method'], 'auth1')
        self.assertEqual(json.loads(auth['username'] + ':' + auth['password'])['username'], 'synthetic')

    def test_unsupported_region_and_unsafe_id_fail_closed(self):
        with patch.dict(sys.modules, {'pulsar': types.SimpleNamespace()}):
            for region, ident in [('eu_west', 'synthetic'), ('eu', '../other')]:
                with self.assertRaises(ValueError):
                    push._open_consumer(ident, SECRET, region)


class EntityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.api = tuya_api_module.TuyaCloudApi('synthetic', SECRET)
        self.entity = lock_module.TuyaSmartLock(self.api, DEVICE, 'Test', 8, push=object())
        self.entity.hass = FakeHass()
        self.now = time.time() - 3
        self.entity._on_push_connection(True)
        self.reads = 0

        async def read(_):
            self.reads += 1
            return LockReading(False, True, True, self.now)
        self.api.async_read_lock_state = read

    def event(self, value, offset=0):
        return push.PushEvent(DEVICE, self.now + offset, 'motor', value)

    async def test_polling_until_motor_then_hourly_only(self):
        await self.entity.async_update()
        self.assertEqual(self.reads, 1)
        self.entity._on_push_event(self.event(True))
        self.assertFalse(self.entity._attr_is_locked)
        self.assertEqual(self.entity.extra_state_attributes['push_status'], 'active')
        for _ in range(10):
            await self.entity.async_update()
        self.assertEqual(self.reads, 1)
        self.entity._last_rest_sync -= 3601
        await self.entity.async_update()
        self.assertEqual(self.reads, 2)

    async def test_auto_lock_no_rest_or_commands(self):
        self.entity._on_push_event(self.event(True))
        self.assertFalse(self.entity._attr_is_locked)
        self.entity._on_push_event(self.event(False, 1))
        self.assertTrue(self.entity._attr_is_locked)
        self.assertEqual(self.reads, 0)

    async def test_duplicates_old_and_conflicts(self):
        self.entity._on_push_event(self.event(False, 1))
        writes = self.entity.state_writes
        self.entity._on_push_event(self.event(False, 1))
        self.entity._on_push_event(self.event(True))
        self.assertEqual(self.entity.state_writes, writes)
        self.assertTrue(self.entity._attr_is_locked)
        self.entity._on_push_event(self.event(True, 1))
        self.assertIsNone(self.entity._attr_is_locked)
        self.assertFalse(self.entity._push_healthy)
        self.entity._on_push_event(self.event(False, 2))
        self.assertTrue(self.entity._attr_is_locked)

    async def test_disconnect_reverts_to_polling_and_unknown(self):
        self.entity._on_push_event(self.event(False))
        self.entity._on_push_connection(False)
        self.assertIsNone(self.entity._attr_is_locked)
        await self.entity.async_update()
        self.assertEqual(self.reads, 1)
        self.entity._on_push_connection(True)
        self.assertFalse(self.entity._push_healthy)
        await self.entity.async_update()
        self.assertEqual(self.reads, 2)

    async def test_explicit_offline_does_not_restore_cached_state(self):
        self.entity._on_push_event(self.event(False))
        self.entity._on_push_event(push.PushEvent(DEVICE, self.now + 1, 'offline'))
        self.assertFalse(self.entity._attr_available)
        await self.entity.async_update()
        self.assertIsNone(self.entity._attr_is_locked)
        self.entity._on_push_event(self.event(True, 2))
        self.assertTrue(self.entity._attr_available)
        self.assertFalse(self.entity._attr_is_locked)

    async def test_rest_in_flight_cannot_overwrite_push(self):
        async def read(_):
            self.entity._on_push_event(self.event(True))
            return LockReading(False, True, True, self.now - 1)
        self.api.async_read_lock_state = read
        await self.entity.async_update()
        self.assertFalse(self.entity._attr_is_locked)

    async def test_push_respects_command_floor(self):
        self.entity._on_push_event(self.event(False))
        self.entity._command_started = self.now + 1
        self.entity._attr_is_locked = None
        self.entity._on_push_event(self.event(True, 0.5))
        self.assertIsNone(self.entity._attr_is_locked)
        self.entity._on_push_event(self.event(True, 2))
        self.assertFalse(self.entity._attr_is_locked)

    async def test_unload_ignores_events(self):
        await self.entity.async_will_remove_from_hass()
        self.entity._on_push_event(self.event(False))
        self.assertIsNone(self.entity._attr_is_locked)

    async def test_online_alone_cannot_restore_old_report(self):
        self.entity._on_push_event(self.event(False))
        self.entity._on_push_event(push.PushEvent(DEVICE, self.now + 1, 'offline'))
        self.entity._on_push_event(push.PushEvent(DEVICE, self.now + 2, 'online'))
        await self.entity.async_update()
        self.assertIsNone(self.entity._attr_is_locked)
        self.assertFalse(self.entity._attr_available)

    async def test_healthy_push_auto_lock_cancels_safety_read(self):
        self.entity._on_push_event(self.event(False))
        async def unlock(_):
            return True
        self.api.async_unlock = unlock
        # Make clock deterministic, including events during the command window.
        with patch.object(lock_module.time, 'time', return_value=self.now + 1):
            await self.entity.async_unlock()
        self.assertEqual(self.entity.hass.scheduled[-1]['delay'], 12)
        self.entity._on_push_event(self.event(True, 1.5))
        self.assertFalse(self.entity._attr_is_locked)
        self.entity._on_push_event(self.event(False, 2))
        self.assertTrue(self.entity._attr_is_locked)
        self.assertTrue(self.entity.hass.scheduled[-1]['cancelled'])
        self.assertEqual(self.reads, 0)

    async def test_healthy_push_missing_confirmation_still_reads(self):
        self.entity._on_push_event(self.event(False))
        async def unlock(_):
            return True
        self.api.async_unlock = unlock
        with patch.object(lock_module.time, 'time', return_value=self.now + 1):
            await self.entity.async_unlock()
        self.assertFalse(self.entity.hass.scheduled[-1]['cancelled'])
        await self.entity.hass.scheduled[-1]['callback'](None)
        self.assertEqual(self.reads, 1)

    async def test_report_before_operating_post_does_not_confirm_command(self):
        self.entity._on_push_event(self.event(False))
        async def unlock(_):
            with patch.object(lock_module.time, 'time', return_value=self.now + 1.6):
                self.entity._on_push_event(self.event(True, 1.5))
            with patch.object(lock_module.time, 'time', return_value=self.now + 2):
                self.api._record_attempt(DEVICE)
            return True
        self.api.async_unlock = unlock
        with patch.object(lock_module.time, 'time', return_value=self.now + 1):
            await self.entity.async_unlock()
        self.assertIsNone(self.entity._attr_is_locked)
        self.assertFalse(self.entity._push_saw_unlock)
        self.assertFalse(self.entity.hass.scheduled[-1]['cancelled'])
