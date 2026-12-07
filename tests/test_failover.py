"""Tests for state selection and command failover."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.components.light import ColorMode
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.entity_failover.const import (
    CONF_COMMAND_TIMEOUT,
    CONF_VERIFY_TIMEOUT,
    DOMAIN,
)

from .conftest import SyntheticClimate, SyntheticLight, SyntheticSwitch, add

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

COLOR = (ColorMode.HS, ColorMode.COLOR_TEMP)


async def create(hass: HomeAssistant, name: str, *sources: str) -> dict[str, Any]:
    """Run the setup flow; return its result."""
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"name": name, "sources": list(sources)}
    )
    await hass.async_block_till_done()
    return dict(result)


async def call(hass: HomeAssistant, service: str, entity_id: str, **data: Any) -> None:
    """Call a service on one entity and wait for it."""
    await hass.services.async_call(
        entity_id.split(".", 1)[0], service, {"entity_id": entity_id, **data}, blocking=True
    )


@pytest.fixture
async def lamp(hass: HomeAssistant) -> tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]:
    """Return a lamp reachable over Wi-Fi and Bluetooth and plugged into a socket, as one light."""
    wifi = SyntheticLight("Lamp Wifi", COLOR)
    bluetooth = SyntheticLight("Lamp Bluetooth", COLOR, limits=(2500, 6500))
    socket = SyntheticSwitch("Lamp Socket")
    await add(hass, wifi, bluetooth, socket)
    result = await create(
        hass, "Lamp", "light.lamp_wifi", "light.lamp_bluetooth", "switch.lamp_socket"
    )
    assert result["type"] == "create_entry", result
    return wifi, bluetooth, socket


async def test_shared_controls(
    hass: HomeAssistant, lamp: tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]
) -> None:
    """The light offers what its lights share; the socket does not narrow it."""
    del lamp
    state = hass.states.get("light.lamp")
    assert set(state.attributes["supported_color_modes"]) == {ColorMode.HS, ColorMode.COLOR_TEMP}
    assert state.attributes["min_color_temp_kelvin"] == 2700
    assert state.attributes["sources"] == [
        "light.lamp_wifi",
        "light.lamp_bluetooth",
        "switch.lamp_socket",
    ]


async def test_state_follows_the_first_usable_source(
    hass: HomeAssistant, lamp: tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]
) -> None:
    """Unavailable sources are skipped; with none left the light is unavailable."""
    wifi, bluetooth, socket = lamp
    assert hass.states.get("light.lamp").attributes["active_entity_id"] == "light.lamp_wifi"
    wifi.set_up(up=False)
    await hass.async_block_till_done()
    assert hass.states.get("light.lamp").attributes["active_entity_id"] == "light.lamp_bluetooth"
    bluetooth.set_up(up=False)
    socket._attr_is_on = True
    socket.set_up(up=True)
    await hass.async_block_till_done()
    state = hass.states.get("light.lamp")
    # Through the socket: on, but nothing known about brightness.
    assert state.state == STATE_ON
    assert state.attributes["active_entity_id"] == "switch.lamp_socket"
    assert state.attributes["brightness"] is None
    socket.set_up(up=False)
    await hass.async_block_till_done()
    assert hass.states.get("light.lamp").state == STATE_UNAVAILABLE


async def test_commands_go_to_the_first_source(
    hass: HomeAssistant, lamp: tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]
) -> None:
    """With everything working only the first source is used."""
    wifi, bluetooth, socket = lamp
    await call(hass, "turn_on", "light.lamp", brightness=40)
    assert wifi.calls == [("on", {"brightness": 40})]
    assert bluetooth.calls == socket.calls == []
    assert "last_failover" not in hass.states.get("light.lamp").attributes


async def test_failed_command_moves_on(
    hass: HomeAssistant, lamp: tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]
) -> None:
    """A source that raises is passed over; the next one gets the full command."""
    wifi, bluetooth, _socket = lamp
    wifi.mode = "fail"
    await call(hass, "turn_on", "light.lamp", brightness=40)
    assert bluetooth.calls == [("on", {"brightness": 40})]
    failover = hass.states.get("light.lamp").attributes["last_failover"]
    assert failover["entity_id"] == "light.lamp_wifi"
    assert "Lamp Wifi failed" in failover["reason"]


async def test_transition_if_any_light_has_it(hass: HomeAssistant) -> None:
    """Regression: one source without transitions hid them for all.

    The source that has them gets the transition; one without gets the
    command without it.
    """
    from homeassistant.components.light import LightEntityFeature  # noqa: PLC0415 - test-local

    wifi = SyntheticLight("Fade Wifi", COLOR)
    wifi._attr_supported_features = LightEntityFeature.TRANSITION
    bluetooth = SyntheticLight("Fade Bluetooth", COLOR)
    await add(hass, wifi, bluetooth)
    result = await create(hass, "Fade", "light.fade_wifi", "light.fade_bluetooth")
    assert result["type"] == "create_entry", result
    features = hass.states.get("light.fade").attributes["supported_features"]
    assert features & LightEntityFeature.TRANSITION
    await call(hass, "turn_on", "light.fade", brightness=40, transition=3)
    assert wifi.calls[-1][1]["transition"] == 3
    wifi.mode = "fail"
    await call(hass, "turn_on", "light.fade", brightness=50, transition=3)
    assert bluetooth.calls == [("on", {"brightness": 50})]


async def test_socket_is_the_last_resort(
    hass: HomeAssistant, lamp: tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]
) -> None:
    """With both lights failing, the socket switches the lamp, without the light settings."""
    wifi, bluetooth, socket = lamp
    wifi.mode = bluetooth.mode = "fail"
    await call(hass, "turn_on", "light.lamp", brightness=40)
    assert socket.calls == [("on", {})]


async def test_every_source_failing_is_reported(
    hass: HomeAssistant, lamp: tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]
) -> None:
    """The error names each source and why it failed."""
    for device in lamp:
        device.mode = "fail"
    with pytest.raises(HomeAssistantError, match=r"Lamp Wifi failed.*Lamp Bluetooth failed"):
        await call(hass, "turn_off", "light.lamp")


async def test_no_usable_source(
    hass: HomeAssistant, lamp: tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]
) -> None:
    """A command with every source down is refused, not attempted."""
    for device in lamp:
        device.set_up(up=False)
    await hass.async_block_till_done()
    entity = hass.data["light"].get_entity("light.lamp")
    with pytest.raises(ServiceValidationError):
        await entity.async_turn_on()
    assert all(device.calls == [] for device in lamp)


async def _set_options(hass: HomeAssistant, entry: ConfigEntry, **options: Any) -> None:
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    defaults = {
        "sources": hass.states.get("light.lamp").attributes["sources"],
        CONF_COMMAND_TIMEOUT: 45,
        CONF_VERIFY_TIMEOUT: 0,
    }
    await hass.config_entries.options.async_configure(flow["flow_id"], {**defaults, **options})
    await hass.async_block_till_done()


async def test_configure_changes_the_sources(
    hass: HomeAssistant, lamp: tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]
) -> None:
    """Configure edits the sources and their order as well as the timeouts."""
    del lamp
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    # The form starts with the current sources.
    suggested = {
        str(key): key.description["suggested_value"]
        for key in flow["data_schema"].schema
        if key.description and "suggested_value" in key.description
    }
    assert suggested["sources"] == ["light.lamp_wifi", "light.lamp_bluetooth", "switch.lamp_socket"]
    await _set_options(hass, entry, sources=["light.lamp_bluetooth", "light.lamp_wifi"])
    state = hass.states.get("light.lamp")
    assert state.attributes["sources"] == ["light.lamp_bluetooth", "light.lamp_wifi"]
    assert state.attributes["active_entity_id"] == "light.lamp_bluetooth"

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {"sources": ["light.lamp_wifi"], CONF_COMMAND_TIMEOUT: 45, CONF_VERIFY_TIMEOUT: 0},
    )
    assert result["errors"] == {"base": "too_few_sources"}


async def test_hanging_source_times_out(
    hass: HomeAssistant, lamp: tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]
) -> None:
    """A source that does not answer within the command timeout is passed over."""
    wifi, bluetooth, _socket = lamp
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await _set_options(hass, entry, **{CONF_COMMAND_TIMEOUT: 1})
    wifi.mode = "hang"
    await call(hass, "turn_off", "light.lamp")
    assert bluetooth.calls == [("off", {})]
    assert "TimeoutError" in hass.states.get("light.lamp").attributes["last_failover"]["reason"]


async def test_unconfirmed_command_moves_on(
    hass: HomeAssistant, lamp: tuple[SyntheticLight, SyntheticLight, SyntheticSwitch]
) -> None:
    """Regression case: a Wi-Fi bulb that accepts a command but does not act on it."""
    wifi, bluetooth, _socket = lamp
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await _set_options(hass, entry, **{CONF_VERIFY_TIMEOUT: 1})
    wifi.mode = "ignore"
    await call(hass, "turn_on", "light.lamp")
    assert bluetooth.calls == [("on", {})]
    assert "did not turn on" in hass.states.get("light.lamp").attributes["last_failover"]["reason"]


async def test_switch_over_mixed_sources(hass: HomeAssistant) -> None:
    """A radio's switch can fall back to the socket and to a light-type source."""
    radio = SyntheticSwitch("Radio")
    socket = SyntheticSwitch("Radio Socket")
    await add(hass, radio, socket)
    result = await create(hass, "Radio Power", "switch.radio", "switch.radio_socket")
    assert result["type"] == "create_entry", result
    radio.mode = "fail"
    await call(hass, "turn_on", "switch.radio_power")
    assert socket.calls == [("on", {})]
    # The radio failed, so the entity follows the socket that did the work.
    assert hass.states.get("switch.radio_power").state == STATE_ON


async def test_thermostat(hass: HomeAssistant) -> None:
    """Thermostats share modes and the overlapping range, and fail over too."""
    lan = SyntheticClimate("Office LAN", [HVACMode.OFF, HVACMode.HEAT], (5, 30))
    cloud = SyntheticClimate("Office Cloud", [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL], (10, 25))
    await add(hass, lan, cloud)
    result = await create(hass, "Office", "climate.office_lan", "climate.office_cloud")
    # Thermostats get a pointer to Better Thermostat before the entry is created.
    assert (result["type"], result["step_id"]) == ("form", "thermostat"), result
    assert result["description_placeholders"] == {
        "better_thermostat": "https://better-thermostat.org/"
    }
    result = dict(await hass.config_entries.flow.async_configure(result["flow_id"], {}))
    await hass.async_block_till_done()
    assert result["type"] == "create_entry", result
    state = hass.states.get("climate.office")
    assert state.attributes["hvac_modes"] == [HVACMode.OFF, HVACMode.HEAT]
    assert (state.attributes["min_temp"], state.attributes["max_temp"]) == (10, 25)
    lan.mode = "fail"
    await call(hass, "set_temperature", "climate.office", temperature=22)
    # Home Assistant passes the source's own entity_id along; the target is what matters.
    assert [(name, data["temperature"]) for name, data in cloud.calls] == [("temperature", 22.0)]
    assert cloud.calls[0][1]["entity_id"] == ["climate.office_cloud"]
