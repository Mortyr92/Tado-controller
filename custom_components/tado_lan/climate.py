"""Climate entities of the Tado LAN integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_TENTHS, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import TadoLanThermostatEntity
from .hap import Mode, TadoWriteError
from .hub import TadoLanConfigEntry

PARALLEL_UPDATES = 0

_MODE_TO_HVAC: dict[Mode, HVACMode] = {
    Mode.OFF: HVACMode.OFF,
    Mode.HEAT: HVACMode.HEAT,
    Mode.COOL: HVACMode.COOL,
    Mode.AUTO: HVACMode.AUTO,
}
_HVAC_TO_MODE: dict[HVACMode, Mode] = {hvac: mode for mode, hvac in _MODE_TO_HVAC.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TadoLanConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    hub = entry.runtime_data

    @callback
    def add(keys: list[str]) -> None:
        async_add_entities(TadoLanClimate(hub, key) for key in keys)

    entry.async_on_unload(hub.async_on_new_thermostats(add))


class TadoLanClimate(TadoLanThermostatEntity, ClimateEntity):
    """One thermostat or radiator valve behind the bridge."""

    _attr_name = None
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = PRECISION_TENTHS

    @property
    def supported_features(self) -> ClimateEntityFeature:
        features = ClimateEntityFeature.TARGET_TEMPERATURE
        modes = self.hvac_modes
        if HVACMode.OFF in modes:
            features |= ClimateEntityFeature.TURN_OFF
            if len(modes) > 1:
                features |= ClimateEntityFeature.TURN_ON
        return features

    @property
    def hvac_modes(self) -> list[HVACMode]:
        thermostat = self._thermostat
        if thermostat is None:
            return []
        return [_MODE_TO_HVAC[mode] for mode in thermostat.supported_modes]

    @property
    def hvac_mode(self) -> HVACMode | None:
        thermostat = self._thermostat
        if thermostat is None or thermostat.mode is None:
            return None
        return _MODE_TO_HVAC[thermostat.mode]

    @property
    def hvac_action(self) -> HVACAction | None:
        thermostat = self._thermostat
        if thermostat is None:
            return None
        if thermostat.heating:
            return HVACAction.HEATING
        if thermostat.cooling:
            return HVACAction.COOLING
        if thermostat.mode is Mode.OFF:
            return HVACAction.OFF
        if thermostat.heating is None:
            return None
        return HVACAction.IDLE

    @property
    def current_temperature(self) -> float | None:
        thermostat = self._thermostat
        return None if thermostat is None else thermostat.current_temperature

    @property
    def target_temperature(self) -> float | None:
        thermostat = self._thermostat
        return None if thermostat is None else thermostat.target_temperature

    @property
    def current_humidity(self) -> float | None:
        thermostat = self._thermostat
        return None if thermostat is None else thermostat.humidity

    @property
    def min_temp(self) -> float:
        thermostat = self._thermostat
        return super().min_temp if thermostat is None else thermostat.min_temperature

    @property
    def max_temp(self) -> float:
        thermostat = self._thermostat
        return super().max_temp if thermostat is None else thermostat.max_temperature

    @property
    def target_temperature_step(self) -> float | None:
        thermostat = self._thermostat
        return None if thermostat is None else thermostat.temperature_step

    async def async_set_temperature(self, **kwargs: Any) -> None:
        mode = None
        if (hvac_mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            mode = self._mode_for(hvac_mode)
        await self._write(temperature=kwargs.get(ATTR_TEMPERATURE), mode=mode)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._write(mode=self._mode_for(hvac_mode))

    def _mode_for(self, hvac_mode: HVACMode) -> Mode:
        if hvac_mode not in self.hvac_modes:
            raise ServiceValidationError(f"{self.name or self.entity_id} does not support {hvac_mode}")
        return _HVAC_TO_MODE[hvac_mode]

    async def _write(self, *, temperature: float | None = None, mode: Mode | None = None) -> None:
        try:
            await self._hub.client.set_state(self._key, temperature=temperature, mode=mode)
        except TadoWriteError as err:
            raise HomeAssistantError(str(err)) from err
