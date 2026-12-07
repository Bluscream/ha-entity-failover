"""Failover lights."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.light import (
    ATTR_COLOR_TEMP_KELVIN,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    color_supported,
)
from homeassistant.const import SERVICE_TOGGLE, SERVICE_TURN_OFF, SERVICE_TURN_ON
from homeassistant.exceptions import ServiceValidationError

from .const import CONF_CAPABILITIES, DOMAIN
from .entity import FailoverEntity, is_on

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - HA signature
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the configured light."""
    async_add_entities([FailoverLight(entry)])


class FailoverLight(FailoverEntity, LightEntity):
    """A light with the controls all its light sources share."""

    def __init__(self, entry: ConfigEntry) -> None:
        """Set the shared color modes and limits."""
        super().__init__(entry)
        capabilities = entry.data[CONF_CAPABILITIES]
        self._attr_supported_color_modes = {
            ColorMode(mode) for mode in capabilities["supported_color_modes"]
        }
        self._attr_supported_features = LightEntityFeature(capabilities["supported_features"])
        if ColorMode.COLOR_TEMP in self._attr_supported_color_modes:
            self._attr_min_color_temp_kelvin = capabilities["min_color_temp_kelvin"]
            self._attr_max_color_temp_kelvin = capabilities["max_color_temp_kelvin"]

    @property
    def is_on(self) -> bool | None:
        """Return whether the active source is on."""
        state = self.active_state
        return is_on(state) if state else None

    @property
    def color_mode(self) -> ColorMode:
        """Return the active light's mode, in the shared color format."""
        modes = self._attr_supported_color_modes or {ColorMode.ONOFF}
        for simple in (ColorMode.ONOFF, ColorMode.BRIGHTNESS):
            if simple in modes:
                return simple
        mode = self.source_attribute("color_mode")
        if mode in modes:
            return ColorMode(mode)
        if ColorMode.HS in modes and mode is not None and color_supported({mode}):
            return ColorMode.HS
        # A non-light source (a socket) reports no mode; any supported one is valid.
        return next(iter(sorted(modes)))

    @property
    def brightness(self) -> int | None:
        """Return the active light's brightness."""
        value = self.source_attribute("brightness")
        return int(value) if value is not None else None

    @property
    def hs_color(self) -> tuple[float, float] | None:
        """Return the active light's color."""
        value = self.source_attribute("hs_color")
        return (float(value[0]), float(value[1])) if value else None

    @property
    def color_temp_kelvin(self) -> int | None:
        """Return the active light's color temperature."""
        value = self.source_attribute(ATTR_COLOR_TEMP_KELVIN)
        return int(value) if value is not None else None

    async def async_turn_on(self, **kwargs: Any) -> None:  # noqa: ANN401 - HA signature
        """Turn on through the first source that does it."""
        kelvin = kwargs.get(ATTR_COLOR_TEMP_KELVIN)
        if kelvin is not None and (
            ColorMode.COLOR_TEMP not in (self._attr_supported_color_modes or set())
            or not self.min_color_temp_kelvin <= kelvin <= self.max_color_temp_kelvin
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="color_temp_out_of_range"
            )
        await self.async_forward(SERVICE_TURN_ON, kwargs)

    async def async_turn_off(self, **kwargs: Any) -> None:  # noqa: ANN401 - HA signature
        """Turn off through the first source that does it."""
        await self.async_forward(SERVICE_TURN_OFF, kwargs)

    async def async_toggle(self, **kwargs: Any) -> None:  # noqa: ANN401 - HA signature
        """Toggle, decided when the command's turn comes rather than when it is queued."""
        await self.async_forward(SERVICE_TOGGLE, kwargs)
