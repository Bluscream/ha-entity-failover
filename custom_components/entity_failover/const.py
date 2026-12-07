"""Constants for Entity Failover."""

from __future__ import annotations

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "entity_failover"
#: Entity types a failover entity can be.
PLATFORMS: Final = (Platform.LIGHT, Platform.SWITCH, Platform.CLIMATE)

CONF_SOURCES: Final = "sources"
CONF_PLATFORM: Final = "platform"
CONF_CAPABILITIES: Final = "capabilities"
CONF_COMMAND_TIMEOUT: Final = "command_timeout"
CONF_VERIFY_TIMEOUT: Final = "verify_timeout"
#: A relay or socket that powers the device; off means the device is off.
CONF_POWER: Final = "power_switch"
CONF_POWER_ON_TIMEOUT: Final = "power_on_timeout"
#: Seconds a powered-up device gets to boot and become reachable.
DEFAULT_POWER_ON_TIMEOUT: Final = 30
#: Entity types that can be a power switch.
POWER_DOMAINS: Final = ("switch", "input_boolean", "light")

#: Seconds a source gets to accept a command before the next one is tried.
#: Bluetooth devices can take tens of seconds to connect.
DEFAULT_COMMAND_TIMEOUT: Final = 45
#: Seconds to wait for a source to show the commanded on/off state; 0 skips the check.
DEFAULT_VERIFY_TIMEOUT: Final = 0

#: Entity types that can only be switched on and off, usable as the last
#: resort of a light or switch, e.g. the socket a lamp or radio is plugged into.
ON_OFF_DOMAINS: Final = frozenset(
    {"light", "switch", "input_boolean", "fan", "media_player", "siren", "humidifier"}
)
#: Source entity types each failover entity type accepts.
SOURCE_DOMAINS: Final[dict[str, frozenset[str]]] = {
    Platform.LIGHT: ON_OFF_DOMAINS,
    Platform.SWITCH: ON_OFF_DOMAINS,
    Platform.CLIMATE: frozenset({"climate"}),
}
