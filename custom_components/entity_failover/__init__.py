"""Entity Failover: one entity backed by several, tried in order.

A failover entity shows the first of its sources that is available, and
sends each command to the first source that carries it out. A light can end
with the socket it is plugged into, a Wi-Fi bulb can fall back to its
Bluetooth twin.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import CONF_PLATFORM, CONF_POWER, CONF_SOURCES, DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Create the entry's device and set up its entity."""
    devices = dr.async_get(hass)
    identifier = (DOMAIN, entry.entry_id)
    is_new = devices.async_get_device_by_identifier(identifier, entry.entry_id) is None
    device = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={identifier},
        name=entry.title,
        manufacturer="Entity Failover",
        model=f"Failover {entry.data[CONF_PLATFORM]}",
    )
    # Start in the first source's area; afterwards the area is the user's to change.
    if is_new and (area_id := _first_source_area(hass, entry)) is not None:
        devices.async_update_device(device.id, area_id=area_id)
    # Home Assistant lists devices that share a connection (MAC, Bluetooth
    # address) or an identifier as "Linked devices"; sharing the sources' and
    # the power switch's makes their devices reachable from this one.
    connections, identifiers = _linked(hass, entry)
    identifiers.add(identifier)
    if connections != device.connections or identifiers != device.identifiers:
        devices.async_update_device(
            device.id, new_connections=connections, new_identifiers=identifiers
        )
    await hass.config_entries.async_forward_entry_setups(entry, [entry.data[CONF_PLATFORM]])
    loaded = (dict(entry.data), dict(entry.options))

    async def _async_entry_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
        # New sources or timeouts need a reload; a rename only renames the device.
        if (dict(entry.data), dict(entry.options)) != loaded:
            hass.config_entries.async_schedule_reload(entry.entry_id)
            return
        _rename_device(hass, entry)

    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    return True


def _rename_device(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Keep the device named after the entry when the entry is renamed."""
    devices = dr.async_get(hass)
    device = devices.async_get_device_by_identifier((DOMAIN, entry.entry_id), entry.entry_id)
    if device is not None and device.name != entry.title:
        devices.async_update_device(device.id, name=entry.title)


def _linked(
    hass: HomeAssistant, entry: ConfigEntry
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """Return the connections and identifiers of the sources' and power switch's devices."""
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    connections: set[tuple[str, str]] = set()
    identifiers: set[tuple[str, str]] = set()
    references = [*entry.data[CONF_SOURCES], *filter(None, [entry.data.get(CONF_POWER)])]
    for reference in references:
        entity_id = er.async_resolve_entity_id(entities, reference)
        registered = entities.async_get(entity_id) if entity_id else None
        if registered is None or registered.device_id is None:
            continue
        # Sub-devices (the sockets of a strip) have nothing of their own to share.
        source_device = devices.async_get(registered.device_id)
        if isinstance(source_device, dr.DeviceEntry):
            connections |= source_device.connections
            identifiers |= {i for i in source_device.identifiers if i[0] != DOMAIN}
    return connections, identifiers


def _first_source_area(hass: HomeAssistant, entry: ConfigEntry) -> str | None:
    """Return the area of the first source, or of its device."""
    entities = er.async_get(hass)
    entity_id = er.async_resolve_entity_id(entities, entry.data[CONF_SOURCES][0])
    registered = entities.async_get(entity_id) if entity_id else None
    if registered is None:
        return None
    if registered.area_id is not None:
        return registered.area_id
    device = dr.async_get(hass).async_get(registered.device_id) if registered.device_id else None
    return device.area_id if device else None


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the entity and its state subscriptions."""
    return await hass.config_entries.async_unload_platforms(entry, [entry.data[CONF_PLATFORM]])
