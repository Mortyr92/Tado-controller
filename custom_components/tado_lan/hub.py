"""The link between one config entry and the bridge client."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from aiohomekit.characteristic_cache import CharacteristicCacheMemory
from aiohomekit.controller.ip.controller import IpController

from homeassistant.components import zeroconf
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_call_later

from .const import (
    CONF_BRIDGE_NAME,
    CONF_PAIRING,
    CONF_POLL_INTERVAL,
    CONF_SETUP_CODE,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    FIRST_CONNECT_TIMEOUT,
    ISSUE_REJECTED,
    REJECTED_ISSUE_DELAY,
)
from .hap import LinkState, TadoBridgeClient, Thermostat

_LOGGER = logging.getLogger(__name__)

type TadoLanConfigEntry = ConfigEntry[TadoLanHub]

_DATA_CONTROLLER = f"{DOMAIN}_controller"


async def async_get_controller(hass: HomeAssistant) -> IpController:
    """Return the HomeKit IP controller that all entries and flows share.

    It uses the mDNS browser of Home Assistant and opens no socket of its own.
    """
    controller: IpController | None = hass.data.get(_DATA_CONTROLLER)
    if controller is None:
        async_zeroconf = await zeroconf.async_get_async_instance(hass)
        controller = IpController(char_cache=CharacteristicCacheMemory(), zeroconf_instance=async_zeroconf)
        await controller.async_start()
        hass.data[_DATA_CONTROLLER] = controller

        async def _stop(_event: Event) -> None:
            await controller.async_stop()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stop)
    return controller


class TadoLanHub:
    """Owns the bridge client of one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, controller: IpController) -> None:
        self.hass = hass
        self.entry = entry
        self.client = TadoBridgeClient(
            controller,
            entry.data[CONF_PAIRING],
            setup_code=entry.data.get(CONF_SETUP_CODE),
            bridge_name=entry.data.get(CONF_BRIDGE_NAME),
            alias=f"{DOMAIN}_{entry.entry_id}",
            poll_interval=entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
            on_pairing_data=self._save_pairing,
        )
        self._known: set[str] = set()
        self._new_thermostat_callbacks: list[Callable[[list[str]], None]] = []
        self._remove_listener: CALLBACK_TYPE | None = None
        self._cancel_issue_timer: CALLBACK_TYPE | None = None
        self._last_link: LinkState | None = None
        self._bridge_info: Any = None

    @property
    def bridge_identifier(self) -> tuple[str, str]:
        return (DOMAIN, self.entry.entry_id)

    def unique_id(self, key: str) -> str:
        """Unique id of a thermostat. A serial number is unique by itself."""
        return f"{self.entry.entry_id}-{key}" if key.startswith("aid-") else key

    def thermostat(self, key: str) -> Thermostat | None:
        return self.client.thermostats.get(key)

    def thermostat_device_info(self, key: str) -> DeviceInfo:
        thermostat = self.client.thermostats[key]
        return DeviceInfo(
            identifiers={(DOMAIN, self.unique_id(key))},
            name=thermostat.name,
            manufacturer=thermostat.manufacturer or "tado",
            model=thermostat.model,
            serial_number=thermostat.serial,
            sw_version=thermostat.firmware,
            via_device=self.bridge_identifier,
        )

    @property
    def bridge_device_info(self) -> DeviceInfo:
        return DeviceInfo(identifiers={self.bridge_identifier})

    async def async_start(self) -> None:
        self._register_bridge_device()
        self._remove_listener = self.client.add_listener(self._on_update)
        self.entry.async_on_unload(
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._async_on_hass_stop)
        )
        await self.client.start()
        link = await self.client.wait_first_result(FIRST_CONNECT_TIMEOUT)
        if link is not LinkState.CONNECTED:
            _LOGGER.warning(
                "The tado bridge is not connected yet (%s). The connection is made in the background",
                link.value,
            )
        self._on_update()

    async def async_stop(self) -> None:
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
        self._cancel_issue()
        await self.client.stop()

    async def _async_on_hass_stop(self, _event: Event) -> None:
        await self.async_stop()

    @callback
    def async_on_new_thermostats(self, add: Callable[[list[str]], None]) -> CALLBACK_TYPE:
        """Call `add` with the keys of thermostats, those known now and later ones."""
        self._new_thermostat_callbacks.append(add)
        if self._known:
            add(sorted(self._known))

        def remove() -> None:
            self._new_thermostat_callbacks.remove(add)

        return remove

    # ------------------------------------------------------------- internals

    def _register_bridge_device(self) -> None:
        info = self.client.bridge
        dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers={self.bridge_identifier},
            manufacturer=(info.manufacturer if info else None) or "tado",
            name=self.entry.title,
            model=info.model if info else None,
            serial_number=info.serial if info else None,
            sw_version=info.firmware if info else None,
        )
        self._bridge_info = info

    @callback
    def _on_update(self) -> None:
        client = self.client
        if client.bridge != self._bridge_info:
            self._register_bridge_device()

        new = sorted(set(client.thermostats) - self._known)
        if new:
            self._known.update(new)
            for add in list(self._new_thermostat_callbacks):
                add(new)

        link = client.link
        if link is self._last_link:
            return
        previous, self._last_link = self._last_link, link
        if link is LinkState.CONNECTED:
            if previous not in (None, LinkState.STARTING):
                _LOGGER.info("The tado bridge is connected again")
            self._cancel_issue()
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
        elif link is LinkState.NEEDS_SETUP_CODE:
            self._cancel_issue()
            _LOGGER.warning("The tado bridge lost its HomeKit pairing and needs the setup code")
            self.entry.async_start_reauth(self.hass)
        elif link is LinkState.REJECTED:
            if self._cancel_issue_timer is None:
                self._cancel_issue_timer = async_call_later(
                    self.hass, REJECTED_ISSUE_DELAY, self._create_rejected_issue
                )
        elif link is LinkState.DISCONNECTED:
            _LOGGER.info("The tado bridge does not answer: %s", client.last_error)

    @property
    def _issue_id(self) -> str:
        return f"{ISSUE_REJECTED}_{self.entry.entry_id}"

    def _cancel_issue(self) -> None:
        if self._cancel_issue_timer is not None:
            self._cancel_issue_timer()
            self._cancel_issue_timer = None

    @callback
    def _create_rejected_issue(self, _now: Any) -> None:
        self._cancel_issue_timer = None
        if self.client.link is not LinkState.REJECTED:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_REJECTED,
            translation_placeholders={"name": self.entry.title},
        )

    @callback
    def _save_pairing(self, pairing_data: dict[str, Any]) -> None:
        """Store the pairing that the client made by itself."""
        _LOGGER.warning("Paired again with the tado bridge; the new pairing is stored")
        device_id = pairing_data["AccessoryPairingID"].lower()
        data = {**self.entry.data, CONF_PAIRING: pairing_data}
        if self.client.bridge_name:
            data[CONF_BRIDGE_NAME] = self.client.bridge_name
        self.hass.config_entries.async_update_entry(self.entry, data=data, unique_id=device_id)
