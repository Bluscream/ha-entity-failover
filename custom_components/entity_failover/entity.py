"""Source selection and command failover shared by all failover entities."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Final

from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TOGGLE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, State, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import (
    CONF_COMMAND_TIMEOUT,
    CONF_PLATFORM,
    CONF_SOURCES,
    CONF_VERIFY_TIMEOUT,
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_VERIFY_TIMEOUT,
    DOMAIN,
    ON_OFF_DOMAINS,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)

_UNUSABLE: Final = (STATE_UNAVAILABLE, STATE_UNKNOWN)
_ON_OFF_SERVICES: Final = (SERVICE_TURN_ON, SERVICE_TURN_OFF, SERVICE_TOGGLE)


class SourceFailedError(HomeAssistantError):
    """A source accepted a command but did not reach the commanded state."""


def translate(
    platform: str, entity_id: str, service: str, data: Mapping[str, Any]
) -> tuple[str, str, dict[str, Any]] | None:
    """Return the call that carries out *service* on *entity_id*, or None if it cannot.

    A source of the failover entity's own type gets the command as it is. Any
    other source can only switch on and off: a light routed to its socket
    loses brightness and colour, a thermostat command has no such route.
    """
    domain = entity_id.split(".", 1)[0]
    if domain == platform:
        # The failover entity's own target must not travel along.
        return domain, service, {k: v for k, v in data.items() if k != ATTR_ENTITY_ID}
    if service in _ON_OFF_SERVICES and domain in ON_OFF_DOMAINS:
        return domain, service, {}
    return None


def is_on(state: State) -> bool:
    """Return whether an on/off-like source is on (a media player that plays counts)."""
    return state.state != STATE_OFF


class FailoverEntity(Entity):
    """Show the first usable source and try the sources in order for each command."""

    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry) -> None:
        """Read the sources and timeouts from the config entry."""
        self._attr_unique_id = entry.entry_id
        # The entity is the main feature of its own device, named after the entry.
        self._attr_has_entity_name = True
        self._attr_name = None
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Entity Failover",
            model=f"Failover {entry.data[CONF_PLATFORM]}",
        )
        self._platform: str = entry.data[CONF_PLATFORM]
        self._references: tuple[str, ...] = tuple(entry.data[CONF_SOURCES])
        self._command_timeout = float(
            entry.options.get(CONF_COMMAND_TIMEOUT, DEFAULT_COMMAND_TIMEOUT)
        )
        self._verify_timeout = float(entry.options.get(CONF_VERIFY_TIMEOUT, DEFAULT_VERIFY_TIMEOUT))
        self._sources: tuple[str, ...] = ()
        self._unsubscribe: CALLBACK_TYPE | None = None
        self._command_lock = asyncio.Lock()
        self._last_failover: dict[str, str] | None = None

    # State

    def _usable(self, entity_id: str) -> State | None:
        state = self.hass.states.get(entity_id)
        return state if state is not None and state.state not in _UNUSABLE else None

    @property
    def active_state(self) -> State | None:
        """Return the state of the first usable source."""
        for entity_id in self._sources:
            if (state := self._usable(entity_id)) is not None:
                return state
        return None

    @property
    def active_is_native(self) -> bool:
        """Return whether the active source is of this entity's own type."""
        state = self.active_state
        return state is not None and state.domain == self._platform

    @property
    def available(self) -> bool:
        """Return whether any source is usable."""
        return self.active_state is not None

    @property
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Expose the sources, the one in use and the last failover."""
        state = self.active_state
        attributes: dict[str, Any] = {
            "active_entity_id": state.entity_id if state else None,
            "sources": list(self._sources),
        }
        if self._last_failover is not None:
            attributes["last_failover"] = self._last_failover
        return attributes

    def source_attribute(self, key: str) -> Any:  # noqa: ANN401 - attributes are untyped
        """Return an attribute of the active source if it is of this entity's own type."""
        state = self.active_state
        if state is None or state.domain != self._platform:
            return None
        return state.attributes.get(key)

    # Source tracking

    async def async_added_to_hass(self) -> None:
        """Follow the sources, including renames in the entity registry."""
        await super().async_added_to_hass()
        self._bind_sources()
        self.async_on_remove(self._unbind_sources)
        self.async_on_remove(
            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed)
        )

    @callback
    def _unbind_sources(self) -> None:
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None

    @callback
    def _bind_sources(self) -> bool:
        """Resolve the stored references; return whether the sources changed."""
        registry = er.async_get(self.hass)
        sources: list[str] = []
        for reference in self._references:
            entity_id = er.async_resolve_entity_id(registry, reference)
            if entity_id is None or entity_id == self.entity_id:
                continue
            registered = registry.async_get(entity_id)
            # Never follow another failover entity: that could loop.
            if registered is None or registered.platform != DOMAIN:
                sources.append(entity_id)
        if self._sources == tuple(sources) and self._unsubscribe is not None:
            return False
        self._unbind_sources()
        self._sources = tuple(sources)
        self._unsubscribe = async_track_state_change_event(
            self.hass, self._sources, self._source_changed
        )
        return True

    @callback
    def _registry_changed(self, _event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        if self._bind_sources():
            self.async_write_ha_state()

    @callback
    def _source_changed(self, _event: Event[EventStateChangedData]) -> None:
        self.async_write_ha_state()

    # Commands

    async def async_forward(self, service: str, data: Mapping[str, Any] | None = None) -> None:
        """Run *service* on the first source that carries it out.

        Sources are tried in order, skipping unusable ones and those that
        cannot carry the command. A source that raises, does not answer within
        the command timeout, or (with a verify timeout) does not reach the
        commanded on/off state, is passed over for the next one.
        """
        async with self._command_lock:
            failures: list[str] = []
            for entity_id in self._sources:
                if self._usable(entity_id) is None:
                    continue
                call = translate(self._platform, entity_id, service, data or {})
                if call is None:
                    continue
                try:
                    await self._async_call(entity_id, *call)
                except Exception as ex:  # noqa: BLE001 - any failure moves on to the next source
                    reason = str(ex) or type(ex).__name__
                    failures.append(f"{entity_id}: {reason}")
                    self._record_failover(entity_id, reason)
                    continue
                return
        if not failures:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_source")
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="all_failed",
            translation_placeholders={"failures": "; ".join(failures)},
        )

    async def _async_call(
        self, entity_id: str, domain: str, service: str, data: dict[str, Any]
    ) -> None:
        wanted = _wanted_state(service, self.hass.states.get(entity_id))
        async with asyncio.timeout(self._command_timeout):
            await self.hass.services.async_call(
                domain,
                service,
                {**data, ATTR_ENTITY_ID: entity_id},
                blocking=True,
                context=self._context,
            )
        if wanted is not None and self._verify_timeout > 0:
            await self._async_wait_for(entity_id, on=wanted)

    async def _async_wait_for(self, entity_id: str, *, on: bool) -> None:
        """Wait until *entity_id* is on (or off); raise if it is not in time."""
        reached = asyncio.Event()

        @callback
        def _check(_event: Event[EventStateChangedData] | None = None) -> None:
            state = self.hass.states.get(entity_id)
            if state is not None and state.state not in _UNUSABLE and is_on(state) == on:
                reached.set()

        unsubscribe = async_track_state_change_event(self.hass, entity_id, _check)
        try:
            _check()
            async with asyncio.timeout(self._verify_timeout):
                await reached.wait()
        except TimeoutError as ex:
            msg = f"did not turn {'on' if on else 'off'} within {self._verify_timeout:g} s"
            raise SourceFailedError(msg) from ex
        finally:
            unsubscribe()

    @callback
    def _record_failover(self, entity_id: str, reason: str) -> None:
        _LOGGER.warning(
            "%s: %s failed (%s), trying the next source", self.entity_id, entity_id, reason
        )
        self._last_failover = {
            "entity_id": entity_id,
            "reason": reason,
            "at": dt_util.utcnow().isoformat(),
        }
        self.async_write_ha_state()


def _wanted_state(service: str, state: State | None) -> bool | None:
    """Return the on/off state *service* should lead to, or None if it is not a power command."""
    if service == SERVICE_TURN_ON:
        return True
    if service == SERVICE_TURN_OFF:
        return False
    if service == SERVICE_TOGGLE and state is not None and state.state not in _UNUSABLE:
        return not is_on(state)
    return None
