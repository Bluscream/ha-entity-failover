"""Tests for a relay or socket that powers the device."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from homeassistant.components.light import ColorMode
from homeassistant.const import STATE_OFF, STATE_ON

from custom_components.entity_failover.const import (
    CONF_COMMAND_TIMEOUT,
    CONF_POWER,
    CONF_POWER_ON_TIMEOUT,
    CONF_VERIFY_TIMEOUT,
    DOMAIN,
)

from .conftest import SyntheticLight, SyntheticSwitch, add
from .test_failover import call

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

COLOR = (ColorMode.HS, ColorMode.COLOR_TEMP)


class Relay(SyntheticSwitch):
    """A relay in front of lights: switching it powers them up or cuts them off."""

    def __init__(self, name: str, *lights: SyntheticLight) -> None:
        """Power *lights*."""
        super().__init__(name)
        self.lights = lights
        self.boot_time = 0.05

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Power the lights; they come up after booting."""
        await super().async_turn_on(**kwargs)
        self.hass.async_create_task(self._boot())

    async def _boot(self) -> None:
        await asyncio.sleep(self.boot_time)
        for light in self.lights:
            light.set_up(up=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Cut the lights off."""
        await super().async_turn_off(**kwargs)
        for light in self.lights:
            light.set_up(up=False)


async def create(
    hass: HomeAssistant, name: str, sources: list[str], power: str | None
) -> dict[str, Any]:
    """Run the setup flow with a power switch."""
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    data: dict[str, Any] = {"name": name, "sources": sources}
    if power:
        data[CONF_POWER] = power
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], data)
    await hass.async_block_till_done()
    return dict(result)


@pytest.fixture
async def ceiling(hass: HomeAssistant) -> tuple[SyntheticLight, SyntheticLight, Relay]:
    """Return a ceiling light in a local and a cloud integration, behind a relay that is off."""
    local = SyntheticLight("Ceiling Local", COLOR)
    cloud = SyntheticLight("Ceiling Cloud", COLOR)
    relay = Relay("Ceiling Relay", local, cloud)
    await add(hass, local, cloud, relay)
    result = await create(
        hass, "Ceiling", ["light.ceiling_local", "light.ceiling_cloud"], "switch.ceiling_relay"
    )
    assert result["type"] == "create_entry", result
    # The relay is off: both lights are unreachable.
    await call(hass, "turn_off", "switch.ceiling_relay")
    relay.calls.clear()
    return local, cloud, relay


async def test_off_behind_a_relay_that_is_off(
    hass: HomeAssistant, ceiling: tuple[SyntheticLight, SyntheticLight, Relay]
) -> None:
    """With the relay off and no source reachable, the light is off, not unavailable."""
    del ceiling
    state = hass.states.get("light.ceiling")
    assert state.state == STATE_OFF
    assert state.attributes["power_switch"] == "switch.ceiling_relay"


async def test_turn_on_powers_up_then_commands(
    hass: HomeAssistant, ceiling: tuple[SyntheticLight, SyntheticLight, Relay]
) -> None:
    """Turning on switches the relay on, waits for the light and sends it everything."""
    local, _cloud, relay = ceiling
    await call(hass, "turn_on", "light.ceiling", brightness=80)
    assert relay.calls == [("on", {})]
    assert local.calls == [("on", {"brightness": 80})]
    state = hass.states.get("light.ceiling")
    assert state.state == STATE_ON
    assert state.attributes["active_entity_id"] == "light.ceiling_local"


async def test_power_on_without_the_device_coming_up(
    hass: HomeAssistant, ceiling: tuple[SyntheticLight, SyntheticLight, Relay]
) -> None:
    """If no source comes up in time, the relay stays on and the light shows on."""
    local, cloud, relay = ceiling
    relay.boot_time = 3600
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {
            "sources": ["light.ceiling_local", "light.ceiling_cloud"],
            CONF_POWER: "switch.ceiling_relay",
            CONF_POWER_ON_TIMEOUT: 1,
            CONF_COMMAND_TIMEOUT: 45,
            CONF_VERIFY_TIMEOUT: 0,
        },
    )
    assert result["type"] == "create_entry", result
    await hass.async_block_till_done()
    entity = hass.data["light"].get_entity("light.ceiling")
    assert entry.options.get(CONF_POWER_ON_TIMEOUT) == 1, entry.options
    assert entity._power_on_timeout == 1
    await call(hass, "turn_on", "light.ceiling", brightness=80)
    assert relay.calls == [("on", {})]
    assert local.calls == cloud.calls == []
    assert hass.states.get("light.ceiling").state == STATE_ON


async def test_relay_is_the_last_resort_for_off(
    hass: HomeAssistant, ceiling: tuple[SyntheticLight, SyntheticLight, Relay]
) -> None:
    """With both lights failing, turning off cuts the power."""
    local, cloud, relay = ceiling
    await call(hass, "turn_on", "light.ceiling")
    local.mode = cloud.mode = "fail"
    relay.calls.clear()
    await call(hass, "turn_off", "light.ceiling")
    assert relay.calls == [("off", {})]
    assert hass.states.get("light.ceiling").state == STATE_OFF


async def test_power_switch_cannot_be_a_source(hass: HomeAssistant) -> None:
    """The relay is either the power switch or a source, not both."""
    light, other = SyntheticLight("P A", COLOR), SyntheticLight("P B", COLOR)
    relay = SyntheticSwitch("P Relay")
    await add(hass, light, other, relay)
    result = await create(hass, "P", ["light.p_a", "switch.p_relay"], "switch.p_relay")
    assert result["errors"] == {"base": "power_is_source"}
    result = await create(hass, "P", ["light.p_a", "light.p_b"], "light.p_missing")
    assert result["errors"] == {"base": "power_invalid"}
