"""Tuya Smart Lock integration."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_ACCESS_ID, CONF_ACCESS_SECRET, CONF_API_REGION, CONF_ENABLE_PUSH, DOMAIN
from .tuya_api import TuyaCloudApi
from .push import BROKERS, PushConsumer

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.LOCK]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Tuya Smart Lock from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    api = TuyaCloudApi(
        access_id=entry.data[CONF_ACCESS_ID],
        access_secret=entry.data[CONF_ACCESS_SECRET],
        region=entry.data[CONF_API_REGION],
    )

    # Share one subscription across all enabled locks in the same project.
    pool = hass.data.setdefault(f"{DOMAIN}_push", {})
    key = (entry.data[CONF_ACCESS_ID], entry.data[CONF_API_REGION])
    push = None
    if entry.options.get(CONF_ENABLE_PUSH, False):
        if key[1] not in BROKERS:
            _LOGGER.warning("Push not available for this region; using REST polling")
        else:
            if key not in pool:
                pool[key] = [PushConsumer(key[0], entry.data[CONF_ACCESS_SECRET], key[1]), 0]
            push = pool[key][0]
            pool[key][1] += 1
    hass.data[DOMAIN][entry.entry_id] = {
        "api": api,
        "entry_data": entry.data,
        "push": push,
        "push_key": key,
    }

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await _release_push(hass, entry)
        raise
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await _release_push(hass, entry)
    return unload_ok


async def _async_reload(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def _release_push(hass, entry):
    data = hass.data[DOMAIN].pop(entry.entry_id, None)
    if not data or data["push"] is None:
        return
    pool = hass.data[f"{DOMAIN}_push"]
    key = data["push_key"]
    pool[key][1] -= 1
    if pool[key][1] == 0:
        push = pool.pop(key)[0]
        await push.async_stop()
