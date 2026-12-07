"""Tests for setting up and changing failover entities."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.components.light import ColorMode
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.entity_failover.const import CONF_SOURCES, DOMAIN

from .conftest import SyntheticClimate, SyntheticLight, SyntheticSwitch, add
from .test_failover import create

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


@pytest.fixture
async def devices(hass: HomeAssistant) -> dict[str, SyntheticLight | SyntheticSwitch]:
    """Two lights, a socket and a thermostat."""
    found = {
        "a": SyntheticLight("A", (ColorMode.BRIGHTNESS,)),
        "b": SyntheticLight("B", (ColorMode.BRIGHTNESS,)),
        "socket": SyntheticSwitch("Socket"),
    }
    await add(hass, *found.values())
    await add(hass, SyntheticClimate("Heater", [HVACMode.HEAT], (5, 30)))
    return found


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize(
    ("sources", "error"),
    [
        (["light.a"], "too_few_sources"),
        (["light.a", "light.missing"], "too_few_sources"),
        (["light.a", "light.a"], "same_source"),
        (["light.a", "climate.heater"], "wrong_type_light"),
        (["climate.heater", "switch.socket"], "wrong_type_climate"),
    ],
)
async def test_invalid_sources(hass: HomeAssistant, sources: list[str], error: str) -> None:
    """Each invalid choice is explained."""
    result = await create(hass, "X", *sources)
    assert result["errors"] == {"base": error}


async def test_light_must_report_during_setup(
    hass: HomeAssistant, devices: dict[str, SyntheticLight | SyntheticSwitch]
) -> None:
    """A light's limits are read at setup; a socket may be off-line then."""
    devices["socket"].set_up(up=False)
    await hass.async_block_till_done()
    assert (await create(hass, "Ok", "light.a", "switch.socket"))["type"] == "create_entry"
    devices["b"].set_up(up=False)
    await hass.async_block_till_done()
    assert (await create(hass, "No", "light.a", "light.b"))["errors"] == {
        "base": "source_unavailable"
    }


@pytest.mark.usefixtures("devices")
async def test_empty_name_and_disabled_source(hass: HomeAssistant) -> None:
    """Finding 18: an empty name and a disabled source were accepted."""
    assert (await create(hass, "  ", "light.a", "light.b"))["errors"] == {"base": "empty_name"}
    er.async_get(hass).async_update_entity("light.b", disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    assert (await create(hass, "X", "light.a", "light.b"))["errors"] == {"base": "disabled_source"}


@pytest.mark.usefixtures("devices")
async def test_light_keeps_a_light(hass: HomeAssistant) -> None:
    """Finding 18: reconfiguring a light down to on/off sources silently lost its controls."""
    await create(hass, "Lamp", "light.a", "light.b")
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_SOURCES: ["switch.socket", "switch.socket"]}
    )
    assert result["errors"] == {"base": "same_source"}
    socket2 = SyntheticSwitch("Socket 2")
    await add(hass, socket2)
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_SOURCES: ["switch.socket", "switch.socket_2"]}
    )
    assert result["errors"] == {"base": "no_native_source"}


@pytest.mark.usefixtures("devices")
async def test_type_follows_the_first_source(hass: HomeAssistant) -> None:
    """A socket first makes a switch; a light first makes a light."""
    assert (await create(hass, "S", "switch.socket", "light.a"))["type"] == "create_entry"
    assert hass.states.get("switch.s") is not None
    assert (await create(hass, "L", "light.a", "switch.socket"))["type"] == "create_entry"
    assert hass.states.get("light.l") is not None


@pytest.mark.usefixtures("devices")
async def test_failover_entities_cannot_be_sources(hass: HomeAssistant) -> None:
    """Following another failover entity could loop."""
    assert (await create(hass, "First", "light.a", "light.b"))["type"] == "create_entry"
    result = await create(hass, "Second", "light.first", "light.a")
    assert result["errors"] == {"base": "failover_source"}


@pytest.mark.usefixtures("devices")
async def test_same_sources_twice(hass: HomeAssistant) -> None:
    """The same list of sources is not set up twice."""
    await create(hass, "First", "light.a", "light.b")
    assert (await create(hass, "Again", "light.a", "light.b"))["errors"] == {
        "base": "already_configured"
    }


@pytest.mark.usefixtures("devices")
async def test_device_in_the_first_source_area(hass: HomeAssistant) -> None:
    """The failover entity is its own device, starting in the first source's area."""
    kitchen = ar.async_get(hass).async_create("Kitchen")
    er.async_get(hass).async_update_entity("light.a", area_id=kitchen.id)
    await create(hass, "Stove Light", "light.a", "switch.socket")
    # Home Assistant puts the area into new entity IDs.
    entry = er.async_get(hass).async_get("light.kitchen_stove_light")
    assert entry is not None
    assert entry.device_id is not None
    device = dr.async_get(hass).async_get(entry.device_id)
    assert device is not None
    assert (device.name, device.area_id) == ("Stove Light", kitchen.id)


@pytest.mark.usefixtures("devices")
async def test_source_devices_are_linked(hass: HomeAssistant) -> None:
    """The failover device shares its sources' connections, so they show as linked devices."""
    # Any loaded entry can own the stand-in source device.
    await create(hass, "Holder", "light.b", "switch.socket")
    holder = hass.config_entries.async_entries(DOMAIN)[0]
    bulb = dr.async_get(hass).async_get_or_create(
        config_entry_id=holder.entry_id,
        identifiers={("test", "bulb")},
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:10:43")},
    )
    er.async_get(hass).async_update_entity("light.a", device_id=bulb.id)
    await create(hass, "Linked", "light.a", "switch.socket")
    entry = er.async_get(hass).async_get("light.linked")
    assert entry is not None
    assert entry.device_id is not None
    device = dr.async_get(hass).async_get(entry.device_id)
    assert device is not None
    assert (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:10:43") in device.connections


@pytest.mark.usefixtures("devices")
async def test_devices_without_a_mac_and_the_power_switch_are_linked(hass: HomeAssistant) -> None:
    """Devices that only have identifiers (Tuya, say) and the power switch's are linked too."""
    await create(hass, "Holder", "light.b", "switch.socket")
    holder = hass.config_entries.async_entries(DOMAIN)[0]
    registry = dr.async_get(hass)
    tuya = registry.async_get_or_create(
        config_entry_id=holder.entry_id, identifiers={("tuya", "bf1234")}
    )
    relay_board = registry.async_get_or_create(
        config_entry_id=holder.entry_id,
        identifiers={("esphome", "board")},
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:99:01")},
    )
    entities = er.async_get(hass)
    entities.async_update_entity("light.a", device_id=tuya.id)
    socket2 = SyntheticSwitch("Relay 2")
    await add(hass, socket2)
    entities.async_update_entity("switch.relay_2", device_id=relay_board.id)
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {
            "name": "Linked",
            "sources": ["light.a", "switch.socket"],
            "power_switch": "switch.relay_2",
        },
    )
    await hass.async_block_till_done()
    assert result["type"] == "create_entry", result
    registered = entities.async_get("light.linked")
    assert registered is not None
    assert registered.device_id is not None
    device = registry.async_get(registered.device_id)
    assert device is not None
    assert ("tuya", "bf1234") in device.identifiers
    assert ("esphome", "board") in device.identifiers
    assert (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:99:01") in device.connections
    assert (DOMAIN, result["result"].entry_id) in device.identifiers


@pytest.mark.usefixtures("devices")
async def test_reconfigure_changes_the_order(hass: HomeAssistant) -> None:
    """Reconfigure keeps the entity and swaps which source comes first."""
    await create(hass, "Lamp", "light.a", "light.b")
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_SOURCES: ["light.b", "light.a"]}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert hass.states.get("light.lamp").attributes["active_entity_id"] == "light.b"
