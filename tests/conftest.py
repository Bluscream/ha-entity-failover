"""Synthetic source devices for Entity Failover tests."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Home Assistant must be imported before anything that imports httpx.
import homeassistant  # noqa: F401 # isort: skip
import pytest
from homeassistant import loader
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.components.climate.const import DATA_COMPONENT as CLIMATE_COMPONENT
from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.components.light.const import DATA_COMPONENT as LIGHT_COMPONENT
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.switch.const import DATA_COMPONENT as SWITCH_COMPONENT
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
async def hass(tmp_path: Path) -> AsyncIterator[HomeAssistant]:
    """Run a real Home Assistant with the light, switch and climate components.

    The pytest-homeassistant-custom-component harness lags Home Assistant
    releases; a plain instance tests against the installed version.
    """
    shutil.copytree(ROOT / "custom_components", tmp_path / "custom_components")
    instance = HomeAssistant(str(tmp_path))
    instance.config.skip_pip = True
    loader.async_setup(instance)
    config: dict[str, Any] = {
        "homeassistant": {
            "latitude": 0,
            "longitude": 0,
            "unit_system": "metric",
            "time_zone": "UTC",
        },
        "light": {},
        "switch": {},
        "climate": {},
    }
    assert await async_from_config_dict(config, instance) is instance
    await instance.async_start()
    yield instance
    await instance.async_stop(force=True)


class Synthetic:
    """Common behaviour: a source that can be down, fail, hang or ignore commands."""

    _attr_should_poll = False

    def __init__(self, name: str) -> None:
        """Name the device; its entity ID follows from the name."""
        self._attr_name = name
        self._attr_unique_id = name
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.up = True
        #: "fail" raises, "hang" never answers, "ignore" answers without changing state,
        #: "late" acts but then does not answer (like a slow refresh after the command),
        #: "drop" goes unavailable when switched off (like a TV losing its network).
        self.mode: str | None = None

    @property
    def available(self) -> bool:
        """Return whether the source reports itself available."""
        return self.up

    def set_up(self, *, up: bool) -> None:
        """Report available or unavailable."""
        self.up = up
        self.async_write_ha_state()  # type: ignore[attr-defined]

    async def _command(self, name: str, data: dict[str, Any]) -> bool:
        """Record a command; return whether to apply it."""
        self.calls.append((name, data))
        if self.mode == "fail":
            msg = f"{self._attr_name} failed"
            raise HomeAssistantError(msg)
        if self.mode == "hang":
            await asyncio.sleep(3600)
        return self.mode != "ignore"


class SyntheticSwitch(Synthetic, SwitchEntity):
    """A switch, e.g. a socket."""

    _attr_is_on = False

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on."""
        if await self._command("on", kwargs):
            self._attr_is_on = True
            self.async_write_ha_state()
            if self.mode == "late":
                await asyncio.sleep(3600)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        if await self._command("off", kwargs):
            if self.mode == "drop":
                self.set_up(up=False)
                return
            self._attr_is_on = False
            self.async_write_ha_state()
            if self.mode == "late":
                await asyncio.sleep(3600)


class SyntheticLight(Synthetic, LightEntity):
    """A light with the given color modes and temperature range."""

    _attr_is_on = False
    _attr_brightness = 128
    _attr_color_temp_kelvin = 3000

    def __init__(
        self, name: str, modes: tuple[ColorMode, ...], limits: tuple[int, int] = (2700, 6500)
    ) -> None:
        """Set the color modes and limits."""
        super().__init__(name)
        self._attr_supported_color_modes = set(modes)
        self._attr_color_mode = modes[0]
        self._attr_min_color_temp_kelvin, self._attr_max_color_temp_kelvin = limits

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on with the given settings."""
        if await self._command("on", kwargs):
            self._attr_is_on = True
            self._attr_brightness = kwargs.get("brightness", self._attr_brightness)
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        if await self._command("off", kwargs):
            self._attr_is_on = False
            self.async_write_ha_state()


class SyntheticClimate(Synthetic, ClimateEntity):
    """A heating thermostat."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_mode = HVACMode.HEAT
    _attr_native_current_temperature = 20.0
    _attr_native_target_temperature = 21.0
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE

    def __init__(self, name: str, modes: list[HVACMode], limits: tuple[float, float]) -> None:
        """Set the modes and the target range."""
        super().__init__(name)
        self._attr_hvac_modes = modes
        self._attr_min_temp, self._attr_max_temp = limits

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the mode."""
        if await self._command("mode", {"hvac_mode": hvac_mode}):
            self._attr_hvac_mode = hvac_mode
            self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target."""
        if await self._command("temperature", kwargs):
            self._attr_native_target_temperature = kwargs["temperature"]
            self.async_write_ha_state()


async def add(hass: HomeAssistant, *devices: Synthetic) -> None:
    """Add synthetic devices to their entity components."""
    for device in devices:
        if isinstance(device, SyntheticLight):
            await hass.data[LIGHT_COMPONENT].async_add_entities([device])
        elif isinstance(device, SyntheticSwitch):
            await hass.data[SWITCH_COMPONENT].async_add_entities([device])
        elif isinstance(device, SyntheticClimate):
            await hass.data[CLIMATE_COMPONENT].async_add_entities([device])
    await hass.async_block_till_done()
