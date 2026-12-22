"""Sensors of the Tado LAN integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import TadoLanBridgeEntity, TadoLanThermostatEntity
from .hap import LinkState
from .hub import TadoLanConfigEntry, TadoLanHub

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TadoLanConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    hub = entry.runtime_data
    async_add_entities([TadoLanLinkSensor(hub)])

    @callback
    def add(keys: list[str]) -> None:
        entities: list[SensorEntity] = []
        for key in keys:
            entities.append(TadoLanTemperature(hub, key))
            if (thermostat := hub.thermostat(key)) is not None and thermostat.has_humidity:
                entities.append(TadoLanHumidity(hub, key))
        async_add_entities(entities)

    entry.async_on_unload(hub.async_on_new_thermostats(add))


class TadoLanTemperature(TadoLanThermostatEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_suggested_display_precision = 1

    def __init__(self, hub: TadoLanHub, key: str) -> None:
        super().__init__(hub, key, "temperature")

    @property
    def native_value(self) -> float | None:
        thermostat = self._thermostat
        return None if thermostat is None else thermostat.current_temperature


class TadoLanHumidity(TadoLanThermostatEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.HUMIDITY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, hub: TadoLanHub, key: str) -> None:
        super().__init__(hub, key, "humidity")

    @property
    def native_value(self) -> float | None:
        thermostat = self._thermostat
        return None if thermostat is None else thermostat.humidity


class TadoLanLinkSensor(TadoLanBridgeEntity, SensorEntity):
    """The state of the link to the bridge, with the reason of a failure."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = [state.value for state in LinkState]
    _attr_translation_key = "link"

    def __init__(self, hub: TadoLanHub) -> None:
        super().__init__(hub, "link")

    @property
    def native_value(self) -> str:
        return self._hub.client.link.value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        diagnostics = self._hub.client.diagnostics()
        counters = diagnostics["counters"]
        return {
            "last_error": diagnostics["last_error"],
            "connects": counters["connects"],
            "automatic_pairings": counters["repairs"],
        }
