"""Failover switches."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import SERVICE_TOGGLE, SERVICE_TURN_OFF, SERVICE_TURN_ON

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
    """Add the configured switch."""
    async_add_entities([FailoverSwitch(entry)])


class FailoverSwitch(FailoverEntity, SwitchEntity):
    """A switch over on/off sources: switches, lights, media players and the like."""

    @property
    def is_on(self) -> bool | None:
        """Return whether the active source is on."""
        state = self.active_state
        return is_on(state) if state else None

    async def async_turn_on(self, **kwargs: Any) -> None:  # noqa: ANN401, ARG002 - HA signature
        """Turn on through the first source that does it."""
        await self.async_forward(SERVICE_TURN_ON)

    async def async_turn_off(self, **kwargs: Any) -> None:  # noqa: ANN401, ARG002 - HA signature
        """Turn off through the first source that does it."""
        await self.async_forward(SERVICE_TURN_OFF)

    async def async_toggle(self, **kwargs: Any) -> None:  # noqa: ANN401, ARG002 - HA signature
        """Toggle, decided when the command's turn comes rather than when it is queued."""
        await self.async_forward(SERVICE_TOGGLE)
