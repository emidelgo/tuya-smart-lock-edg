"""Offline regression tests for the EDG HTTP hardening."""

import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from test_discovery import api_module


class HttpSecurityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.api = api_module.TuyaCloudApi("test-id", "test-secret")
        self.response = MagicMock(status=200)
        self.response.json = AsyncMock(return_value={"success": True, "result": {}})
        self.context = MagicMock()
        self.context.__aenter__.return_value = self.response
        self.session = MagicMock()
        self.session.get.return_value = self.context
        self.session.post.return_value = self.context
        self.session_context = MagicMock()
        self.session_context.__aenter__.return_value = self.session
        self.session_factory = MagicMock(return_value=self.session_context)
        self.timeout_factory = MagicMock(return_value=SimpleNamespace(total=15))
        for name, value in (("ClientSession", self.session_factory), ("ClientTimeout", self.timeout_factory)):
            patcher = patch.object(api_module.aiohttp, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def seed_token(self):
        self.api._token = "test-token"
        self.api._token_expiry = time.time() + 3600

    async def test_token_request_omits_secret_and_blocks_redirects(self):
        self.response.json.return_value = {"success": True, "result": {"access_token": "token", "expire_time": 3600}}
        await self.api._ensure_token()
        args, kwargs = self.session.get.call_args
        self.assertEqual(args[0], "https://openapi.tuyaeu.com/v1.0/token?grant_type=1")
        self.assertNotIn("secret", kwargs["headers"])
        self.assertNotIn("test-secret", repr(kwargs))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["headers"]["sign_method"], "HMAC-SHA256")
        self.timeout_factory.assert_called_once_with(total=15)
        self.assertFalse(self.session_factory.call_args.kwargs["trust_env"])

    async def test_get_and_post_disable_redirects(self):
        self.seed_token()
        await self.api._request("GET", "/test")
        await self.api._request("POST", "/test", {"test": True})
        for request in (self.session.get, self.session.post):
            self.assertFalse(request.call_args.kwargs["allow_redirects"])
            self.assertEqual(request.call_args.kwargs["headers"]["access_token"], "test-token")
            self.assertNotIn("test-secret", repr(request.call_args))

    async def test_http_redirect_and_error_rejected_without_parsing(self):
        self.seed_token()
        for status in (301, 302, 307, 308, 401, 429, 500):
            with self.subTest(status=status):
                self.response.status = status
                with self.assertRaisesRegex(ConnectionError, "Tuya HTTP error"):
                    await self.api._request("GET", "/test")
        self.response.json.assert_not_awaited()

    async def test_malformed_envelopes_rejected(self):
        self.seed_token()
        for data in (None, [], {}, {"success": "true"}, {"success": 1}):
            with self.subTest(data=data):
                self.response.json.return_value = data
                with self.assertRaisesRegex(ConnectionError, "Invalid Tuya response"):
                    await self.api._request("GET", "/test")

    async def test_json_error_does_not_expose_payload(self):
        self.seed_token()
        self.response.json.side_effect = ValueError("test-secret")
        with self.assertRaises(ConnectionError) as raised:
            await self.api._request("GET", "/test")
        self.assertNotIn("test-secret", str(raised.exception))
        self.assertTrue(raised.exception.__suppress_context__)

    async def test_timeout_does_not_trigger_alternate_unlock(self):
        self.seed_token()
        self.api._async_get_ticket = AsyncMock(return_value="ticket")
        self.context.__aenter__.side_effect = asyncio.TimeoutError()
        with self.assertRaises(ConnectionError):
            await self.api.async_unlock("device")
        self.api._async_get_ticket.assert_awaited_once()
        self.session.post.assert_called_once()

    async def test_bad_token_data_does_not_install_token(self):
        for result in (None, {}, {"access_token": "", "expire_time": 3600}, {"access_token": "token", "expire_time": True}, {"access_token": "token", "expire_time": float("inf")}):
            with self.subTest(result=result):
                self.response.json.return_value = {"success": True, "result": result}
                with self.assertRaises(ConnectionError):
                    await self.api._ensure_token()
                self.assertIsNone(self.api._token)

    async def test_auth_failure_does_not_log_remote_message(self):
        self.response.json.return_value = {"success": False, "msg": "test-secret"}
        with self.assertLogs(api_module._LOGGER, level="ERROR") as logs:
            self.assertFalse(await self.api.async_test_credentials())
        self.assertNotIn("test-secret", "\n".join(logs.output))

    async def test_unknown_method_never_sends_request(self):
        with self.assertRaises(ValueError):
            await self.api._request("DELETE", "/test")
        self.session_factory.assert_not_called()

    async def test_credential_check_handles_network_timeout(self):
        self.context.__aenter__.side_effect = asyncio.TimeoutError()
        self.assertFalse(await self.api.async_test_credentials())
