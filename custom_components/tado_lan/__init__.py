"""Tado LAN: local control of a tado bridge without the tado cloud."""

from __future__ import annotations

import asyncio
import logging

from aiohomekit.exceptions import HomeKitException

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_PAIRING, DOMAIN
from .hub import TadoLanConfigEntry, TadoLanHub, async_get_controller

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.CLIMATE, Platform.SENSOR]

_REMOVE_PAIRING_TIMEOUT = 15.0


async def async_setup_entry(hass: HomeAssistant, entry: TadoLanConfigEntry) -> bool:
    controller = await async_get_controller(hass)
    hub = TadoLanHub(hass, entry, controller)
    await hub.async_start()
    entry.runtime_data = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TadoLanConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: TadoLanConfigEntry) -> None:
    """Remove the pairing from the bridge, so it accepts a new controller."""
    controller = await async_get_controller(hass)
    pairing_data = dict(entry.data[CONF_PAIRING])
    alias = f"{DOMAIN}_remove_{entry.entry_id}"
    pairing = controller.load_pairing(alias, pairing_data)
    if pairing is None:
        return
    try:
        async with asyncio.timeout(_REMOVE_PAIRING_TIMEOUT):
            await pairing.remove_pairing(pairing_data["iOSPairingId"])
    except (HomeKitException, OSError, TimeoutError) as err:
        _LOGGER.warning(
            "Could not remove the pairing from the tado bridge (%s). "
            "Reset HomeKit on the bridge before you pair it again",
            err,
        )
    finally:
        controller.pairings.pop(pairing_data["AccessoryPairingID"].lower(), None)
        controller.aliases.pop(alias, None)
        try:
            await pairing.shutdown()
        except (HomeKitException, OSError):
            pass
