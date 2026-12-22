"""Binary sensors of the Tado LAN integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import TadoLanBridgeEntity, TadoLanThermostatEntity
from .hub import TadoLanConfigEntry, TadoLanHub

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TadoLanConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    hub = entry.runtime_data
    async_add_entities([TadoLanHeatDemand(hub), TadoLanConnectivity(hub)])

    @callback
    def add(keys: list[str]) -> None:
        async_add_entities(TadoLanHeating(hub, key) for key in keys)

    entry.async_on_unload(hub.async_on_new_thermostats(add))


class TadoLanHeating(TadoLanThermostatEntity, BinarySensorEntity):
    """On while the bridge reports this thermostat as heating."""

    _attr_device_class = BinarySensorDeviceClass.HEAT
    _attr_translation_key = "heating"

    def __init__(self, hub: TadoLanHub, key: str) -> None:
        super().__init__(hub, key, "heating")

    @property
    def is_on(self) -> bool | None:
        thermostat = self._thermostat
        return None if thermostat is None else thermostat.heating


class TadoLanHeatDemand(TadoLanBridgeEntity, BinarySensorEntity):
    """On while the bridge reports at least one thermostat as heating."""

    _attr_device_class = BinarySensorDeviceClass.HEAT
    _attr_translation_key = "heat_demand"

    def __init__(self, hub: TadoLanHub) -> None:
        super().__init__(hub, "heat_demand")

    @property
    def available(self) -> bool:
        return self._hub.client.any_heating is not None

    @property
    def is_on(self) -> bool | None:
        return self._hub.client.any_heating

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        heating = sorted(t.name for t in self._hub.client.thermostats.values() if t.available and t.heating)
        return {"heating": heating}


class TadoLanConnectivity(TadoLanBridgeEntity, BinarySensorEntity):
    """On while the connection to the bridge is up."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "bridge_connection"

    def __init__(self, hub: TadoLanHub) -> None:
        super().__init__(hub, "connection")

    @property
    def is_on(self) -> bool:
        return self._hub.client.connected
