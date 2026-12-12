"""Tuya Cloud API client for Smart Lock operations."""

import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from dataclasses import dataclass
from urllib.parse import quote

import aiohttp

from .const import (
    API_REGIONS,
    DOOR_OPERATE_ENDPOINT,
    LOCK_CATEGORIES,
    PASSWORD_FREE_OPEN_DOOR_ENDPOINT,
    REMOTE_UNLOCKS_ENDPOINT,
    SHADOW_PROPERTIES_ENDPOINT,
    STATUS_ENDPOINT,
    TICKET_ENDPOINT,
)

_LOGGER = logging.getLogger(__name__)

# Tuya error codes meaning the project cannot use an endpoint at all
# (permission deny, uri path invalid). Other failures are treated as transient.
_ENDPOINT_NOT_AUTHORIZED_CODES = {1106, 1108}
_HTTP_TIMEOUT_SECONDS = 15
_MAX_DISCOVERY_PAGES = 100


def _valid_device_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is not None


def _device_path(template: str, device_id: str) -> str:
    if not _valid_device_id(device_id):
        raise ConnectionError("Invalid Tuya device identifier")
    return template.format(device_id=device_id)


@dataclass(frozen=True)
class LockReading:
    """Last timestamped device report, not proof of physical position."""

    unlocked: bool | None
    reported: bool = False
    auto_lock: bool = False
    reported_at: float | None = None


def _reading_from_datapoints(
    values: dict,
    times: dict | None = None,
    command_at: float | None = None,
) -> LockReading:
    """Never infer bolt position from auto-lock or untimestamped status."""
    motor = values.get("lock_motor_state")
    auto_lock = values.get("automatic_lock") is True
    motor_time = (times or {}).get("lock_motor_state")
    now = time.time()
    if (
        type(motor) is bool
        and type(motor_time) in (int, float)
        and 0 < motor_time <= now
        and (command_at is None or motor_time > command_at)
    ):
        return LockReading(unlocked=motor, reported=True, auto_lock=auto_lock, reported_at=motor_time)
    return LockReading(unlocked=None, auto_lock=auto_lock)


class TuyaCloudApi:
    """Tuya Cloud API client for lock operations."""

    def __init__(self, access_id: str, access_secret: str, region: str = "eu") -> None:
        self._access_id = access_id
        self._access_secret = access_secret
        self._base_url = f"https://{API_REGIONS[region]}"
        self._token: str | None = None
        self._token_lock = asyncio.Lock()
        self._token_expiry: float = 0
        self._uid: str | None = None
        # Tuya server time (seconds) of the last accepted lock/unlock command, per device.
        self._last_command_at: dict[str, float] = {}
        self._shadow_unsupported = False
        self._last_attempt_at: dict[str, float] = {}
        self._latest_motor_report: dict[str, tuple[float, bool | None]] = {}
        self._command_report_floor: dict[str, float] = {}

    async def _ensure_token(self) -> None:
        """Get or refresh the access token."""
        if self._token and time.time() < self._token_expiry:
            return

        async with self._token_lock:
            if self._token and time.time() < self._token_expiry:
                return
            await self._refresh_token()

    async def _refresh_token(self) -> None:
        """Refresh once per client; caller holds the token lock."""
        url = f"{self._base_url}/v1.0/token?grant_type=1"
        t = str(int(time.time() * 1000))

        string_to_sign = (
            "GET\n"
            + hashlib.sha256(b"").hexdigest()
            + "\n\n"
            + "/v1.0/token?grant_type=1"
        )
        sign_str = self._access_id + t + string_to_sign
        sign = hmac.new(
            self._access_secret.encode(),
            sign_str.encode(),
            hashlib.sha256,
        ).hexdigest().upper()

        headers = {
            "client_id": self._access_id,
            "sign": sign,
            "t": t,
            "sign_method": "HMAC-SHA256",
        }

        data = await self._send_http("GET", url, headers)
        if data.get("success") is not True:
            _LOGGER.error("Failed to get Tuya token")
            raise ConnectionError("Tuya rejected token request")

        result = data.get("result")
        if not isinstance(result, dict):
            raise ConnectionError("Invalid Tuya token response")
        token = result.get("access_token")
        expiry = result.get("expire_time")
        if (
            not isinstance(token, str) or not 1 <= len(token) <= 4096
            or any(not 33 <= ord(char) <= 126 for char in token)
            or type(expiry) not in (int, float)
            or not 0 < expiry <= 2**53
        ):
            raise ConnectionError("Invalid Tuya token response")
        self._token = token
        self._token_expiry = time.time() + max(0, expiry - 60)
        self._uid = result.get("uid")

    def _sign_request(self, method: str, path: str, body: str = "") -> dict:
        """Build signed headers for a Tuya API request."""
        t = str(int(time.time() * 1000))
        content_hash = hashlib.sha256(body.encode()).hexdigest()
        string_to_sign = f"{method}\n{content_hash}\n\n{path}"
        sign_str = self._access_id + self._token + t + string_to_sign
        sign = hmac.new(
            self._access_secret.encode(),
            sign_str.encode(),
            hashlib.sha256,
        ).hexdigest().upper()

        return {
            "client_id": self._access_id,
            "access_token": self._token,
            "sign": sign,
            "t": t,
            "sign_method": "HMAC-SHA256",
            "Content-Type": "application/json",
        }

    async def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        """Make a signed request to the Tuya API."""
        if method not in ("GET", "POST"):
            raise ValueError("Unsupported Tuya HTTP method")
        await self._ensure_token()
        url = f"{self._base_url}{path}"
        body_str = json.dumps(body) if body else ""
        headers = self._sign_request(method, path, body_str)

        return await self._send_http(method, url, headers, body_str)

    @staticmethod
    async def _send_http(method: str, url: str, headers: dict, body: str = "") -> dict:
        """Use HTTPS defaults, bounded requests and no automatic redirects.

        Transport errors must propagate: an interrupted command may have been
        accepted by Tuya, so it must not trigger the alternate unlock endpoint.
        """
        if method not in ("GET", "POST"):
            raise ValueError("Unsupported Tuya HTTP method")
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=_HTTP_TIMEOUT_SECONDS),
                trust_env=False,
            ) as session:
                request = (
                    session.get(url, headers=headers, allow_redirects=False)
                    if method == "GET"
                    else session.post(url, headers=headers, data=body, allow_redirects=False)
                )
                async with request as response:
                    if not 200 <= response.status < 300:
                        raise ConnectionError(f"Tuya HTTP error: {response.status}")
                    data = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            raise ConnectionError("Tuya transport or JSON response error") from None
        if not isinstance(data, dict) or type(data.get("success")) is not bool:
            raise ConnectionError("Invalid Tuya response envelope")
        return data

    async def async_test_credentials(self) -> bool:
        """Test if the credentials are valid."""
        try:
            self._token = None
            self._token_expiry = 0
            await self._ensure_token()
            return True
        except ConnectionError:
            return False

    async def async_discover_devices(self) -> list[dict]:
        """Discover lock devices linked to this account."""
        await self._ensure_token()

        # Use the associated-users endpoint which lists all devices linked via the app.
        # It returns 20 devices per page by default, so on accounts with more devices
        # the locks can fall outside the first page and never be discovered. Ask for
        # the largest page and follow last_row_key until the account is exhausted.
        # Query params have to stay alphabetically sorted or the signature is rejected.
        all_devices = []
        last_row_key = None

        seen_cursors = set()
        for _ in range(_MAX_DISCOVERY_PAGES):
            path = "/v1.0/iot-01/associated-users/devices?"
            if last_row_key:
                path += f"last_row_key={quote(last_row_key, safe='')}&"
            path += "size=100"

            resp = await self._request("GET", path)

            if not resp.get("success"):
                _LOGGER.error("Failed to list devices")
                return []

            # Response structure: result.devices (list)
            result = resp.get("result", {})
            if isinstance(result, list):
                all_devices.extend(result)
                break
            if not isinstance(result, dict):
                raise ConnectionError("Invalid Tuya discovery response")

            page = result.get("devices", [])
            if not isinstance(page, list):
                raise ConnectionError("Invalid Tuya discovery page")
            all_devices.extend(page)
            last_row_key = result.get("last_row_key")

            if not result.get("has_more") or not page or not last_row_key:
                break
            if not isinstance(last_row_key, str) or len(last_row_key) > 2048 or last_row_key in seen_cursors:
                raise ConnectionError("Invalid or repeated Tuya discovery cursor")
            seen_cursors.add(last_row_key)
        else:
            raise ConnectionError("Tuya discovery page limit exceeded")

        devices = []
        seen_devices = set()
        for device in all_devices:
            if not isinstance(device, dict) or not _valid_device_id(device.get("id")):
                continue
            category = device.get("category", "")
            if isinstance(category, str) and category in LOCK_CATEGORIES and device["id"] not in seen_devices:
                seen_devices.add(device["id"])
                devices.append({
                    "id": device["id"],
                    "name": device.get("name", device["id"]),
                    "category": category,
                    "model": device.get("model", ""),
                    "product_name": device.get("product_name", ""),
                })

        _LOGGER.debug(
            "Discovery: %d device(s) linked to the cloud project, %d lock(s) matched; categories seen: %s",
            len(all_devices),
            len(devices),
            ", ".join(sorted({str(d.get("category") or "?") for d in all_devices if isinstance(d, dict)})) or "none",
        )
        return devices

    async def async_check_remote_unlock(self, device_id: str) -> bool:
        """Check if remote unlock without password is enabled."""
        path = _device_path(REMOTE_UNLOCKS_ENDPOINT, device_id)
        resp = await self._request("GET", path)

        if not resp.get("success"):
            _LOGGER.warning("Could not check remote unlock status")
            raise ConnectionError("Unable to verify Tuya remote unlock setting")

        result = resp.get("result")
        if not isinstance(result, list):
            raise ConnectionError("Invalid Tuya remote unlock response")
        matches = [item.get("open") for item in result if isinstance(item, dict)
                   and item.get("remote_unlock_type") == "remoteUnlockWithoutPwd"]
        if matches:
            if len(matches) != 1 or type(matches[0]) is not bool:
                raise ConnectionError("Ambiguous Tuya remote unlock response")
            return matches[0]

        return False

    async def async_get_auto_lock_time(self, device_id: str) -> int | None:
        """Get the auto-lock delay in seconds from device status."""
        path = _device_path(STATUS_ENDPOINT, device_id)
        resp = await self._request("GET", path)

        if not resp.get("success"):
            return None

        result = resp.get("result")
        if not isinstance(result, list):
            return None
        for dp in result:
            if isinstance(dp, dict) and dp.get("code") == "auto_lock_time":
                value = dp.get("value")
                return value if type(value) is int and value >= 0 else None

        return None

    async def _async_get_ticket(self, device_id: str) -> str | None:
        """Request a temporary password-free ticket for a lock command."""
        path = _device_path(TICKET_ENDPOINT, device_id)
        ticket_resp = await self._request("POST", path)

        if not ticket_resp.get("success"):
            _LOGGER.error("Failed to get ticket")
            return None

        result = ticket_resp.get("result")
        ticket = result.get("ticket_id") if isinstance(result, dict) else None
        if not isinstance(ticket, str) or not ticket.strip() or len(ticket) > 4096:
            raise ConnectionError("Invalid Tuya ticket response")
        return ticket

    def _record_command(self, device_id: str, resp: dict) -> None:
        """Remember when Tuya accepted a command, using the server clock when available."""
        server_ms = resp.get("t")
        if type(server_ms) in (int, float) and 0 < server_ms <= 2**53:
            self._last_command_at[device_id] = server_ms / 1000
        else:
            self._last_command_at[device_id] = time.time()

    def _record_attempt(self, device_id: str) -> None:
        """Invalidate all reports already observed before an operating POST."""
        self._last_attempt_at[device_id] = max(
            time.time(), self._last_attempt_at.get(device_id, 0)
        )
        previous = self._latest_motor_report.get(device_id)
        if previous is not None:
            self._command_report_floor[device_id] = max(
                previous[0], self._command_report_floor.get(device_id, 0)
            )

    async def async_unlock(self, device_id: str) -> bool:
        """Unlock the door via ticket flow."""
        ticket_id = await self._async_get_ticket(device_id)
        if ticket_id is None:
            return False

        path = _device_path(DOOR_OPERATE_ENDPOINT, device_id)
        self._record_attempt(device_id)
        unlock_resp = await self._request("POST", path, {"ticket_id": ticket_id, "open": True})

        if unlock_resp.get("success") is True and unlock_resp.get("result") is True:
            self._record_command(device_id, unlock_resp)
            _LOGGER.info("Tuya accepted unlock command")
            return True

        if unlock_resp.get("success"):
            return False  # Contradictory result: do not send another command.

        # Only the specific legacy unsupported-device response permits fallback.
        # Other failures may be ambiguous (e.g. a device or server timeout).
        if unlock_resp.get("msg") != "not support this device":
            _LOGGER.warning("Tuya unlock refused or uncertain; no alternate command sent")
            return False

        # Some locks reject door-operate (e.g. "not support this device") but
        # accept Tuya's password-free open-door endpoint, which documents
        # support for Bluetooth and video locks. Retry once there with a fresh
        # ticket. The legacy message is not a guarantee of physical state.
        _LOGGER.warning("door-operate refused unlock; retrying with password-free open-door")
        ticket_id = await self._async_get_ticket(device_id)
        if ticket_id is None:
            return False

        path = _device_path(PASSWORD_FREE_OPEN_DOOR_ENDPOINT, device_id)
        self._record_attempt(device_id)
        open_resp = await self._request("POST", path, {"ticket_id": ticket_id})

        if open_resp.get("success") is True and open_resp.get("result") is True:
            self._record_command(device_id, open_resp)
            _LOGGER.info("Tuya accepted password-free open-door command")
            return True

        _LOGGER.error("Failed to unlock using either endpoint")
        return False

    async def async_lock(self, device_id: str) -> bool:
        """Lock the door via ticket flow."""
        ticket_id = await self._async_get_ticket(device_id)
        if ticket_id is None:
            return False

        path = _device_path(DOOR_OPERATE_ENDPOINT, device_id)
        self._record_attempt(device_id)
        lock_resp = await self._request("POST", path, {"ticket_id": ticket_id, "open": False})

        if lock_resp.get("success") is not True or lock_resp.get("result") is not True:
            _LOGGER.error("Failed to lock")
            return False

        self._record_command(device_id, lock_resp)
        _LOGGER.info("Tuya accepted lock command")
        return True

    async def async_get_lock_state(self, device_id: str) -> bool | None:
        """Return True if unlocked, False if locked, None when unknown."""
        reading = await self.async_read_lock_state(device_id)
        return reading.unlocked if reading is not None else None

    async def async_read_lock_state(self, device_id: str) -> LockReading | None:
        """Use timestamped shadow reports even at startup; status is not proof."""
        # Reports may arrive while the operating POST is still in flight.
        # Use the attempt start, not the later acceptance response timestamp.
        # A report at/before the attempt is still not a valid new observation.
        command_at = self._last_attempt_at.get(device_id)
        if command_at is None:
            command_at = self._last_command_at.get(device_id)
        # Never accept a pre-existing report as evidence after a new command,
        # even if the host clock moved backwards.
        # Capture the report floor at command time, not on each poll.
        if command_at is not None:
            command_at = max(command_at, self._command_report_floor.get(device_id, 0))
        if not self._shadow_unsupported:
            reading = await self._async_read_shadow_state(device_id, command_at)
            if reading is not None:
                return reading

        path = _device_path(STATUS_ENDPOINT, device_id)
        resp = await self._request("GET", path)

        if resp.get("success") is not True:
            code = resp.get("code")
            _LOGGER.warning("Failed to get status (Tuya code: %s)", code if type(code) is int else "unknown")
            return None

        result = resp.get("result")
        if not isinstance(result, list):
            return None
        values = {
            dp.get("code"): dp.get("value")
            for dp in result
            if isinstance(dp, dict) and isinstance(dp.get("code"), str)
        }
        return _reading_from_datapoints(values)

    async def _async_read_shadow_state(self, device_id: str, command_at: float | None) -> LockReading | None:
        """Read timestamped datapoints; None means fall back to the device status."""
        path = _device_path(SHADOW_PROPERTIES_ENDPOINT, device_id)
        resp = await self._request("GET", path)

        if resp.get("success") is not True:
            if type(resp.get("code")) is int and resp["code"] in _ENDPOINT_NOT_AUTHORIZED_CODES:
                self._shadow_unsupported = True
            code = resp.get("code")
            _LOGGER.debug("Shadow properties unavailable (Tuya code: %s)", code if type(code) is int else "unknown")
            return None

        result = resp.get("result")
        properties = result.get("properties") if isinstance(result, dict) else None
        if not isinstance(properties, list):
            return None

        values: dict = {}
        times: dict = {}
        for prop in properties:
            if not isinstance(prop, dict) or not isinstance(prop.get("code"), str) or not prop["code"]:
                continue
            if prop["code"] in values:
                # Conflicting or duplicated reports cannot establish position.
                return LockReading(unlocked=None)
            values[prop["code"]] = prop.get("value")
            report_ms = prop.get("time")
            if type(report_ms) in (int, float) and 0 < report_ms <= 2**53:
                times[prop["code"]] = report_ms / 1000

        reading = _reading_from_datapoints(values, times, command_at)
        if not reading.reported:
            return reading
        return self._accept_report(device_id, reading)

    def accept_push_report(self, device_id: str, unlocked: bool, timestamp: float) -> LockReading:
        """Apply the same command floor and monotonic report checks as REST."""
        command_at = self._last_attempt_at.get(device_id, self._last_command_at.get(device_id))
        if command_at is not None:
            command_at = max(command_at, self._command_report_floor.get(device_id, 0))
        reading = _reading_from_datapoints(
            {"lock_motor_state": unlocked}, {"lock_motor_state": timestamp}, command_at
        )
        return self._accept_report(device_id, reading) if reading.reported else reading

    def _accept_report(self, device_id: str, reading: LockReading) -> LockReading:
        report_time = reading.reported_at
        previous = self._latest_motor_report.get(device_id)
        if previous is not None:
            if report_time < previous[0]:
                return LockReading(unlocked=None, auto_lock=reading.auto_lock)
            if report_time == previous[0] and reading.unlocked != previous[1]:
                # Once contradictory, this timestamp cannot establish state.
                self._latest_motor_report[device_id] = (report_time, None)
                return LockReading(unlocked=None, auto_lock=reading.auto_lock)
        self._latest_motor_report[device_id] = (report_time, reading.unlocked)
        return reading
