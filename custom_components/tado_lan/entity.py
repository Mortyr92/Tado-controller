"""Base classes of the Tado LAN entities."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity

from .hap import Thermostat
from .hub import TadoLanHub


class TadoLanEntity(Entity):
    """An entity that follows the bridge client."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: TadoLanHub) -> None:
        self._hub = hub

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._hub.client.add_listener(self._handle_update))

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()


class TadoLanBridgeEntity(TadoLanEntity):
    """An entity of the bridge itself."""

    def __init__(self, hub: TadoLanHub, suffix: str) -> None:
        super().__init__(hub)
        self._attr_unique_id = f"{hub.entry.entry_id}-{suffix}"
        self._attr_device_info = hub.bridge_device_info


class TadoLanThermostatEntity(TadoLanEntity):
    """An entity of one thermostat behind the bridge."""

    def __init__(self, hub: TadoLanHub, key: str, suffix: str | None = None) -> None:
        super().__init__(hub)
        self._key = key
        base = hub.unique_id(key)
        self._attr_unique_id = f"{base}-{suffix}" if suffix else base
        self._attr_device_info = hub.thermostat_device_info(key)

    @property
    def _thermostat(self) -> Thermostat | None:
        return self._hub.thermostat(self._key)

    @property
    def available(self) -> bool:
        thermostat = self._thermostat
        return self._hub.client.connected and thermostat is not None and thermostat.available
