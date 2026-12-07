"""Failover thermostats."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.components.climate.const import (
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACAction,
)
from homeassistant.const import SERVICE_TURN_OFF, SERVICE_TURN_ON
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import CONF_CAPABILITIES
from .entity import FailoverEntity

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the configured thermostat."""
    async_add_entities([FailoverClimate(entry, hass.config.units.temperature_unit)])


class FailoverClimate(FailoverEntity, ClimateEntity):
    """A thermostat with the modes and temperature range all its sources share."""

    def __init__(self, entry: ConfigEntry, unit: str) -> None:
        """Set the shared modes and limits, converted to Home Assistant's unit."""
        super().__init__(entry)
        capabilities = entry.data[CONF_CAPABILITIES]
        self._attr_native_temperature_unit = unit
        self._attr_hvac_modes = [HVACMode(mode) for mode in capabilities["hvac_modes"]]
        self._attr_supported_features = ClimateEntityFeature(capabilities["supported_features"])
        if "min_temp" in capabilities:
            original_unit = capabilities["unit"]
            minimum = capabilities["min_temp"]
            self._attr_min_temp = TemperatureConverter.convert(minimum, original_unit, unit)
            self._attr_max_temp = TemperatureConverter.convert(
                capabilities["max_temp"], original_unit, unit
            )
            if step := capabilities.get("target_temp_step"):
                self._attr_target_temperature_step = round(
                    TemperatureConverter.convert(minimum + step, original_unit, unit)
                    - self._attr_min_temp,
                    3,
                )

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Return the active thermostat's mode."""
        state = self.active_state
        return HVACMode(state.state) if state and state.state in HVACMode else None

    @property
    def native_current_temperature(self) -> float | None:
        """Return the active thermostat's measured temperature."""
        return self._float("current_temperature")

    @property
    def native_target_temperature(self) -> float | None:
        """Return the active thermostat's target."""
        return self._float("temperature")

    @property
    def native_target_temperature_low(self) -> float | None:
        """Return the lower target of the active thermostat."""
        return self._float("target_temp_low")

    @property
    def native_target_temperature_high(self) -> float | None:
        """Return the upper target of the active thermostat."""
        return self._float("target_temp_high")

    @property
    def hvac_action(self) -> HVACAction | None:
        """Return what the active thermostat is doing."""
        action = self.source_attribute("hvac_action")
        return HVACAction(action) if action in HVACAction else None

    def _float(self, key: str) -> float | None:
        value = self.source_attribute(key)
        return float(value) if value is not None else None

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set a shared mode."""
        await self.async_forward(SERVICE_SET_HVAC_MODE, {"hvac_mode": hvac_mode})

    async def async_set_temperature(self, **kwargs: Any) -> None:  # noqa: ANN401 - HA signature
        """Set a shared target temperature or range."""
        await self.async_forward(SERVICE_SET_TEMPERATURE, kwargs)

    async def async_turn_on(self) -> None:
        """Turn on through the first thermostat that does it."""
        await self.async_forward(SERVICE_TURN_ON)

    async def async_turn_off(self) -> None:
        """Turn off through the first thermostat that does it."""
        await self.async_forward(SERVICE_TURN_OFF)
