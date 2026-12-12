"""Lock entity for Tuya Smart Lock."""

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

import aiohttp

from homeassistant.components.lock import LockEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import CONF_DEVICE_ID, CONF_DEVICE_NAME, DOMAIN

_LOGGER = logging.getLogger(__name__)

DEFAULT_AUTO_LOCK_DELAY = 3
SCAN_INTERVAL = timedelta(seconds=30)
PUSH_RESYNC_INTERVAL = 3600
# Reject overlapping commands in the entity rather than queueing them in HA.
PARALLEL_UPDATES = 0
# Seconds before retrying a state read that failed or returned nothing usable.
STATE_RETRY_DELAY = 15
MAX_CONSECUTIVE_READ_FAILURES = 3
# Follow-up reads for startup and uncertain commands (read-only).
MAX_FOLLOW_UP_READS = 3
# Nominal seconds after command acceptance, not a physical state prediction.
FAST_READ_OFFSETS = (1, 3, 7)
LOCK_READ_OFFSETS = (*FAST_READ_OFFSETS, 15)
AUTO_LOCK_READ_OFFSETS = (1, 4, 10)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up lock entity from config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    api = data["api"]
    entry_data = data["entry_data"]
    device_id = entry_data[CONF_DEVICE_ID]
    device_name = entry_data[CONF_DEVICE_NAME]

    # Read auto_lock_time from device
    try:
        auto_lock_time = await api.async_get_auto_lock_time(device_id)
    except (ConnectionError, aiohttp.ClientError, asyncio.TimeoutError):
        # An optional timing hint must not prevent the entity from loading.
        _LOGGER.warning("Could not read auto-lock delay; using default verification timing")
        auto_lock_time = None
    if type(auto_lock_time) is not int or not 0 <= auto_lock_time <= 3600:
        auto_lock_time = DEFAULT_AUTO_LOCK_DELAY

    async_add_entities(
        [TuyaSmartLock(api, device_id, device_name, auto_lock_time, data.get("push"))],
        True,
    )


class TuyaSmartLock(LockEntity):
    """Lock entity that controls a Tuya smart lock via Cloud API."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = True

    def __init__(self, api, device_id: str, device_name: str, auto_lock_time: int, push=None) -> None:
        self._api = api
        self._device_id = device_id
        self._auto_lock_time = auto_lock_time
        self._attr_unique_id = f"tuya_smart_lock_{device_id}"
        self._attr_available = False
        self._attr_is_locked = None
        self._attr_is_locking = False
        self._attr_is_unlocking = False
        self._device_name = device_name
        self._cancel_verify = None
        self._follow_up_reads = 0
        self._command_verification = False
        self._verification_plan: list[int] = []
        self._verification_offset = 0
        self._confirm_after = 0
        self._command_active = False
        self._generation = 0
        self._removed = False
        self._read_lock = asyncio.Lock()
        self._consecutive_read_failures = 0
        self._last_successful_read = None
        self._last_reported_state = None
        self._last_reported_at = None
        self._last_read_status = "not_read"
        self._push = push
        self._push_unsubscribe = None
        self._push_connected = False
        self._push_confirmed = False
        self._push_revision = 0
        self._last_push_at = None
        self._last_rest_sync = float("-inf")
        self._last_push_event = None
        self._offline_at = None
        self._command_started = 0.0
        self._push_command_unlock = False
        self._push_saw_unlock = False

    @property
    def device_info(self):
        """Link to the existing Tuya device if present, otherwise create our own."""
        return {
            "identifiers": {("tuya", self._device_id)},
            "name": self._device_name,
            "manufacturer": "Tuya",
        }

    @property
    def extra_state_attributes(self):
        """Expose report age separately from cloud connectivity, no secrets."""
        return {
            "last_successful_read": self._last_successful_read,
            "last_reported_state": self._last_reported_state,
            "last_reported_at": self._last_reported_at,
            "consecutive_read_failures": self._consecutive_read_failures,
            "last_read_status": self._last_read_status,
            "push_status": ("disabled" if self._push is None else
                            "active" if self._push_healthy else
                            "awaiting_report" if self._push_connected else "fallback"),
            "last_push_at": self._last_push_at,
        }

    async def async_added_to_hass(self) -> None:
        """Retry the initial read later if it failed while Home Assistant started."""
        await super().async_added_to_hass()
        if self._push is not None:
            self._push_unsubscribe = self._push.subscribe(
                self._device_id, self._on_push_event, self._on_push_connection
            )
        if self._attr_is_locked is None:
            self._follow_up_reads = 0
            self._schedule_verification(STATE_RETRY_DELAY)

    async def async_update(self) -> None:
        """Refresh the most recent reported cloud state (periodic or manual)."""
        if not self._push_healthy or time.monotonic() - self._last_rest_sync >= PUSH_RESYNC_INTERVAL:
            await self._async_refresh()

    @property
    def _push_healthy(self):
        return self._push_connected and self._push_confirmed and self._offline_at is None

    def _on_push_connection(self, connected):
        if self._removed or connected == self._push_connected:
            return
        self._push_connected = connected
        self._push_confirmed = False
        self._push_revision += 1
        self._last_rest_sync = float("-inf")
        if not connected:
            self._attr_is_locked = None
            self._last_read_status = "push_disconnected"
        self.async_write_ha_state()

    def _on_push_event(self, event):
        if self._removed or not self._push_connected or event.device_id != self._device_id:
            return
        previous = self._last_push_event
        if previous is not None and event.timestamp < previous.timestamp:
            return
        if previous == event:
            return
        if event.kind == "offline":
            if self._last_reported_at is not None and event.timestamp < datetime.fromisoformat(self._last_reported_at).timestamp():
                return
            self._offline_at = event.timestamp
            self._push_confirmed = False
            self._attr_is_locked = None
            self._attr_available = False
            self._last_read_status = "device_offline"
        elif event.kind == "online":
            if self._offline_at is None:
                return
            # An online event alone does not establish a fresh bolt report.
            self._push_confirmed = False
            self._last_rest_sync = float("-inf")
            self._attr_is_locked = None
            self._last_read_status = "awaiting_report"
        elif event.kind == "motor":
            if event.timestamp <= self._command_started:
                return
            if self._offline_at is not None and event.timestamp <= self._offline_at:
                return
            reading = self._api.accept_push_report(self._device_id, event.value, event.timestamp)
            if not reading.reported:
                # Never replace a newer REST/push reading with a stale event.
                current_stamp = datetime.fromtimestamp(event.timestamp, timezone.utc).isoformat()
                if (previous is None or previous.kind != "motor" or previous.timestamp != event.timestamp) and self._last_reported_at != current_stamp:
                    return
                self._push_confirmed = False
                self._attr_is_locked = None
                self._last_read_status = "conflicting_push_report"
            else:
                self._offline_at = None
                self._push_confirmed = True
                self._attr_available = True
                self._consecutive_read_failures = 0
                self._attr_is_locked = not reading.unlocked
                self._last_reported_state = "unlocked" if reading.unlocked else "locked"
                self._last_reported_at = datetime.fromtimestamp(reading.reported_at, timezone.utc).isoformat()
                self._last_read_status = "push_reported"
                self._last_push_at = datetime.now(timezone.utc).isoformat()
                if self._push_command_unlock and reading.unlocked:
                    self._push_saw_unlock = True
                if not reading.unlocked and (not self._push_command_unlock or self._push_saw_unlock):
                    self._verification_plan.clear()
                    self._command_verification = False
                    self._cancel_pending_verification()
        else:
            return
        self._last_push_event = event
        self._push_revision += 1
        self.async_write_ha_state()

    async def _async_refresh(self):
        """Serialize reads and discard results superseded by a command/removal."""
        generation = self._generation
        async with self._read_lock:
            if self._removed or self._command_active or generation != self._generation:
                return None
            revision = self._push_revision
            reading = await self._async_get_real_state()
            if revision != self._push_revision:
                return None
            if self._removed or self._command_active or generation != self._generation:
                return None
            if self._offline_at is not None:
                # A cached cloud response does not establish a device is online.
                if reading is None or not reading.reported or reading.reported_at is None or reading.reported_at <= self._offline_at:
                    return None
                self._offline_at = None
            if reading is None:
                self._push_confirmed = False
                self._consecutive_read_failures += 1
                self._last_read_status = "read_failed"
                # Never present the last report as current after a failed read.
                self._attr_is_locked = None
                if self._consecutive_read_failures >= MAX_CONSECUTIVE_READ_FAILURES:
                    if self._attr_available:
                        _LOGGER.warning("Lock state unavailable after consecutive read failures")
                    self._attr_available = False
                return None
            self._consecutive_read_failures = 0
            self._last_successful_read = datetime.now(timezone.utc).isoformat()
            self._last_rest_sync = time.monotonic()
            self._attr_available = True
            if not reading.reported or type(reading.unlocked) is not bool:
                self._push_confirmed = False
                self._attr_is_locked = None
                self._last_read_status = "no_usable_report"
                return None
            self._attr_is_locked = not reading.unlocked
            self._last_read_status = "reported"
            self._last_reported_state = "unlocked" if reading.unlocked else "locked"
            self._last_reported_at = (
                datetime.fromtimestamp(reading.reported_at, timezone.utc).isoformat()
                if reading.reported_at is not None else None
            )
            return reading

    async def _async_get_real_state(self):
        """Read cloud state while converting expected transport failures to unknown."""
        try:
            return await self._api.async_read_lock_state(self._device_id)
        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
            ConnectionError,
            KeyError,
            TypeError,
            ValueError,
        ) as err:
            _LOGGER.warning(
                "Could not read lock state: %s",
                type(err).__name__,
            )
            return None

    async def async_lock(self, **kwargs) -> None:
        """Request locking without assuming that the bolt moved."""
        await self._async_command(unlock=False)

    async def async_unlock(self, **kwargs) -> None:
        """Request unlocking without assuming that the bolt moved."""
        await self._async_command(unlock=True)

    async def _async_command(self, *, unlock: bool) -> None:
        """Reject simultaneous commands rather than queue a delayed opening."""
        if self._removed or self._command_active:
            raise HomeAssistantError("Another lock command is active or the entity was removed")
        self._command_active = True
        self._command_started = time.time()
        self._push_command_unlock = unlock
        self._push_saw_unlock = False
        self._generation += 1
        self._cancel_pending_verification()
        self._follow_up_reads = 0
        self._command_verification = False
        self._verification_plan.clear()
        self._verification_offset = 0
        self._attr_is_locked = None
        self._attr_is_locking = not unlock
        self._attr_is_unlocking = unlock
        delay = STATE_RETRY_DELAY
        try:
            self.async_write_ha_state()
            command = self._api.async_unlock if unlock else self._api.async_lock
            if await command(self._device_id) is not True:
                raise HomeAssistantError("Tuya did not confirm acceptance of the lock command")
            self._attr_available = True
            self._command_verification = True
            if self._push_healthy:
                # A report received while obtaining the ticket may predate the
                # operating POST. Recheck the command floor after it completes.
                event = self._last_push_event
                if self._attr_is_locked is not None and event is not None and event.kind == "motor":
                    current = self._api.accept_push_report(self._device_id, event.value, event.timestamp)
                    if not current.reported:
                        self._attr_is_locked = None
                        self._push_saw_unlock = False

                # Healthy push: one read-only safety check if the final report never arrives.
                self._confirm_after = self._auto_lock_time + 4 if unlock else 15
                self._verification_plan = [self._confirm_after]
                if self._attr_is_locked is True and (not unlock or self._push_saw_unlock):
                    self._verification_plan.clear()
                    self._command_verification = False
            elif unlock:
                # Always verify after the auto-lock window as well as early.
                # The timing hint is not evidence that the bolt moved.
                self._confirm_after = self._auto_lock_time + 1
                self._verification_plan = sorted(set(FAST_READ_OFFSETS) | {
                    self._auto_lock_time + offset for offset in AUTO_LOCK_READ_OFFSETS
                })
            else:
                self._confirm_after = 1
                self._verification_plan = list(LOCK_READ_OFFSETS)
        except (ConnectionError, aiohttp.ClientError, asyncio.TimeoutError):
            self._attr_available = False
            raise
        finally:
            self._command_active = False
            self._attr_is_locking = False
            self._attr_is_unlocking = False
            if not self._removed:
                if self._command_verification:
                    self._schedule_next_command_read()
                elif not self._push_healthy or self._attr_is_locked is None:
                    self._schedule_verification(delay)
                self.async_write_ha_state()

    def _schedule_next_command_read(self) -> None:
        """Schedule one bounded read; delays are relative to the preceding read.

        Slow requests can shift this schedule later, never earlier than the
        nominal auto-lock window. No lock/unlock command is sent here.
        """
        if not self._verification_plan:
            return
        offset = self._verification_plan.pop(0)
        delay = offset - self._verification_offset
        self._verification_offset = offset
        self._schedule_verification(delay)

    def _schedule_verification(self, delay: int) -> None:
        """Replace pending verification; callbacks cannot outlive a generation."""
        self._cancel_pending_verification()
        generation = self._generation

        async def verify(now):
            if not self._removed and generation == self._generation:
                await self._async_verify_after_auto_lock(now)

        self._cancel_verify = async_call_later(self.hass, delay, verify)

    def _cancel_pending_verification(self) -> None:
        """Cancel a pending post-command state verification."""
        if self._cancel_verify is not None:
            self._cancel_verify()
            self._cancel_verify = None

    async def async_will_remove_from_hass(self) -> None:
        """Cancel delayed work when Home Assistant removes the entity."""
        self._removed = True
        if self._push_unsubscribe is not None:
            self._push_unsubscribe()
            self._push_unsubscribe = None
        self._generation += 1
        self._cancel_pending_verification()
        await super().async_will_remove_from_hass()

    async def _async_verify_after_auto_lock(self, _now) -> None:
        """Refresh the lock state after a command, retrying a bounded number of times."""
        if self._removed or self._command_active:
            return
        generation = self._generation
        revision = self._push_revision
        self._cancel_verify = None
        reading = await self._async_refresh()
        if self._removed or self._command_active or generation != self._generation or revision != self._push_revision:
            return

        if self._command_verification:
            # Even a reported locked state before the expected auto-lock
            # window cannot end the early checks. After the window, a valid
            # locked report ends the burst; otherwise exhaust its fixed budget.
            if (
                self._verification_offset >= self._confirm_after
                and reading is not None
                and reading.reported
                and reading.unlocked is False
            ):
                self._verification_plan.clear()
            self._schedule_next_command_read()
        elif reading is None:
            if self._follow_up_reads < MAX_FOLLOW_UP_READS:
                self._follow_up_reads += 1
                self._schedule_verification(STATE_RETRY_DELAY)
        elif (
            reading.unlocked
            and reading.reported
            and reading.auto_lock
            and self._follow_up_reads < MAX_FOLLOW_UP_READS
        ):
            # The device itself still reports "unlocked" although auto-lock is
            # enabled: a Bluetooth lock may have received the command late, or
            # the door did not re-lock. Read again after another auto-lock window.
            self._follow_up_reads += 1
            self._schedule_verification(self._auto_lock_time + 1)

        # Diagnostics change even when the reported lock state does not.
        self.async_write_ha_state()
