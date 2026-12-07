"""Source selection and command failover shared by all failover entities."""

from __future__ import annotations

import asyncio
import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TOGGLE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventStateChangedData,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .config_flow import SourceError, capabilities_for
from .const import (
    CONF_CAPABILITIES,
    CONF_COMMAND_TIMEOUT,
    CONF_PLATFORM,
    CONF_POWER,
    CONF_POWER_ON_TIMEOUT,
    CONF_SOURCES,
    CONF_VERIFY_TIMEOUT,
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_POWER_ON_TIMEOUT,
    DEFAULT_VERIFY_TIMEOUT,
    DOMAIN,
    ON_OFF_DOMAINS,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)

#: States that say nothing about the device; such a source is not shown.
_NO_STATE: Final = (STATE_UNAVAILABLE, STATE_UNKNOWN)
_POWER_SERVICES: Final = (SERVICE_TURN_ON, SERVICE_TURN_OFF, SERVICE_TOGGLE)
#: LightEntityFeature.TRANSITION, without importing the light platform here.
_TRANSITION: Final = 32
ATTR_TRANSITION: Final = "transition"
#: The only light settings turning off takes.
_OFF_KEYS: Final = frozenset({"transition", "flash"})
#: Media player states that mean the device is on (as Home Assistant's groups count them).
_MEDIA_ON: Final = frozenset({"on", "playing", "paused", "idle", "buffering"})
#: Seconds a source that failed a command is passed over, unless it changes state first.
SUSPECT_COOLDOWN: Final = 300.0
#: State attributes the shared capabilities are computed from.
_CAPABILITY_KEYS: Final = (
    "supported_color_modes",
    "min_color_temp_kelvin",
    "max_color_temp_kelvin",
    "supported_features",
    "hvac_modes",
    "min_temp",
    "max_temp",
    "target_temp_step",
)
#: Failover entities whose command is running further up the current call chain.
#: Service calls run in the caller's task or in tasks copied from it, so a
#: command that comes back through a group or template still sees the outer one.
_RUNNING: ContextVar[frozenset[str]] = ContextVar("entity_failover_running", default=frozenset())


class SourceFailedError(HomeAssistantError):
    """A source accepted a command but did not reach the commanded state."""


def translate(
    platform: str,
    entity_id: str,
    service: str,
    data: Mapping[str, Any],
    state: State | None = None,
) -> tuple[str, str, dict[str, Any]] | None:
    """Return the call that carries out *service* on *entity_id*, or None if it cannot.

    A source of the failover entity's own type gets the command as it is,
    except a transition it does not support. Any other source can only switch
    on and off: a light routed to its socket loses brightness and colour, a
    thermostat command has no such route.
    """
    domain = entity_id.split(".", 1)[0]
    if domain == platform:
        # The failover entity's own target must not travel along.
        sent = {k: v for k, v in data.items() if k != ATTR_ENTITY_ID}
        if (
            domain == "light"
            and ATTR_TRANSITION in sent
            and state is not None
            and not int(state.attributes.get("supported_features", 0)) & _TRANSITION
        ):
            del sent[ATTR_TRANSITION]
        return domain, service, sent
    if service in _POWER_SERVICES and domain in ON_OFF_DOMAINS:
        return domain, service, {}
    return None


def is_on(state: State) -> bool:
    """Return whether an on/off-like source is on; for media players, any active state."""
    if state.domain == "media_player":
        return state.state in _MEDIA_ON
    return state.state == STATE_ON


@dataclass
class _Guard:
    """Keeps the commanded power state while a timed-out source may still act late."""

    on: bool
    winner: str
    until: float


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
        self._entry = entry
        self._platform: str = entry.data[CONF_PLATFORM]
        self._references: tuple[str, ...] = tuple(entry.data[CONF_SOURCES])
        self._command_timeout = float(
            entry.options.get(CONF_COMMAND_TIMEOUT, DEFAULT_COMMAND_TIMEOUT)
        )
        self._verify_timeout = float(entry.options.get(CONF_VERIFY_TIMEOUT, DEFAULT_VERIFY_TIMEOUT))
        self._power_reference: str | None = entry.data.get(CONF_POWER)
        self._power_on_timeout = float(
            entry.options.get(CONF_POWER_ON_TIMEOUT, DEFAULT_POWER_ON_TIMEOUT)
        )
        #: The relay or socket that powers the device, if any.
        self._power: str | None = None
        self._sources: tuple[str, ...] = ()
        self._unsubscribe: CALLBACK_TYPE | None = None
        self._command_lock = asyncio.Lock()
        self._command_task: asyncio.Task[Any] | None = None
        #: Bumped by every power command; a queued older one is then skipped.
        self._power_seq = 0
        #: Sources that failed a command, with the time until they are trusted again.
        self._suspects: dict[str, float] = {}
        self._guard: _Guard | None = None
        self._last_failover: dict[str, str] | None = None

    # State

    def _shown(self, entity_id: str) -> State | None:
        """Return the state of a source that says something about the device."""
        state = self.hass.states.get(entity_id)
        return state if state is not None and state.state not in _NO_STATE else None

    def _commandable(self, entity_id: str) -> bool:
        """Return whether a source can take commands; ``unknown`` ones can (optimistic ones)."""
        state = self.hass.states.get(entity_id)
        return state is not None and state.state != STATE_UNAVAILABLE

    def _is_suspect(self, entity_id: str) -> bool:
        until = self._suspects.get(entity_id)
        if until is None:
            return False
        if time.monotonic() >= until:
            del self._suspects[entity_id]
            return False
        return True

    @property
    def active_state(self) -> State | None:
        """Return the first trusted source that has a state, else the first with a state.

        A source that just failed a command is passed over: its state is
        likely stale while another source is doing the work.
        """
        fallback: State | None = None
        for entity_id in self._sources:
            if (state := self._shown(entity_id)) is None:
                continue
            if not self._is_suspect(entity_id):
                return state
            fallback = fallback or state
        if fallback is None and self._power is not None:
            # No source reachable: the device's power tells whether it is on;
            # behind a relay that is off, it is off rather than unavailable.
            return self._shown(self._power)
        return fallback

    @property
    def available(self) -> bool:
        """Return whether any source, or the power switch, has a state."""
        return self.active_state is not None

    @property
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Expose the sources, the one in use and the last failover."""
        state = self.active_state
        attributes: dict[str, Any] = {
            "active_entity_id": state.entity_id if state else None,
            "sources": list(self._sources),
        }
        if self._power is not None:
            attributes["power_switch"] = self._power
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
        self._refresh_capabilities()

    async def async_will_remove_from_hass(self) -> None:
        """Stop a command still running, so it cannot act after a newer entity took over."""
        if self._command_task is not None and not self._command_task.done():
            self._command_task.cancel()
        await super().async_will_remove_from_hass()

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
        power = (
            er.async_resolve_entity_id(registry, self._power_reference)
            if self._power_reference
            else None
        )
        if (
            self._sources == tuple(sources)
            and self._power == power
            and self._unsubscribe is not None
        ):
            return False
        self._unbind_sources()
        self._sources = tuple(sources)
        self._power = power
        tracked = [*self._sources, *([power] if power else [])]
        self._unsubscribe = async_track_state_change_event(self.hass, tracked, self._source_changed)
        return True

    @callback
    def _registry_changed(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        data = event.data
        watched = {*self._sources, *self._references, self._power, self._power_reference}
        if data["action"] == "update" and not (
            data["entity_id"] in watched or data.get("old_entity_id") in watched
        ):
            return
        if self._bind_sources():
            self.async_write_ha_state()

    @callback
    def _source_changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        entity_id = event.data["entity_id"]
        if new is not None and (old is None or old.state != new.state):
            # A source whose state moves is alive again.
            self._suspects.pop(entity_id, None)
        self._check_guard(entity_id, new)
        if new is not None and new.domain == self._platform and _capabilities_changed(old, new):
            self._refresh_capabilities()
        self.async_write_ha_state()

    @callback
    def _refresh_capabilities(self) -> None:
        """Re-read the shared controls; if they changed, store them, which reloads the entity.

        Only possible while every source of the entity's own type reports.
        """
        try:
            capabilities = capabilities_for(self.hass, self._platform, list(self._sources))
        except SourceError:
            return
        if capabilities == self._entry.data.get(CONF_CAPABILITIES):
            return
        _LOGGER.info("%s: the sources' shared controls changed, reloading", self.entity_id)
        self.hass.config_entries.async_update_entry(
            self._entry, data={**self._entry.data, CONF_CAPABILITIES: capabilities}
        )

    # Commands

    async def async_forward(self, service: str, data: Mapping[str, Any] | None = None) -> None:
        """Run *service* on the first source that carries it out.

        Trusted sources are tried in order, then those that failed recently.
        A source is passed over when it is unavailable, cannot carry the
        command, raises, does not answer within the command timeout, or (with
        a confirmation timeout) does not reach the commanded on/off state. A
        power command waiting behind another is dropped once a newer power
        command arrives.
        """
        running = _RUNNING.get()
        if self.entity_id in running:
            # A source leads back here (a group or template containing this
            # entity); waiting for the lock would only end at the timeout.
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="loop",
                translation_placeholders={"entity_id": self.entity_id},
            )
        # Captured now: a state write during a long failover may reset it.
        context = self._context
        power = service in _POWER_SERVICES
        if power:
            self._power_seq += 1
        seq = self._power_seq
        async with self._command_lock:
            if power and seq != self._power_seq:
                _LOGGER.debug("%s: %s superseded by a newer command", self.entity_id, service)
                return
            self._command_task = asyncio.current_task()
            token = _RUNNING.set(running | {self.entity_id})
            try:
                await self._async_run(service, data or {}, context)
            finally:
                _RUNNING.reset(token)
                self._command_task = None

    async def _async_run(
        self, service: str, data: Mapping[str, Any], context: Context | None
    ) -> None:
        if service == SERVICE_TOGGLE:
            # Resolved under the lock, against the state the earlier command left.
            state = self.active_state
            if state is not None and is_on(state):
                service = SERVICE_TURN_OFF
                data = {k: v for k, v in data.items() if k in _OFF_KEYS}
            else:
                service = SERVICE_TURN_ON
        if service == SERVICE_TURN_ON and not await self._async_power_up(context):
            # Powered on, but no source came up in time: the device is on,
            # without the requested settings.
            return
        failures: list[str] = []
        timed_out = False
        ordered = [e for e in self._sources if not self._is_suspect(e)]
        ordered += [e for e in self._sources if e not in ordered]
        if self._power is not None and self._power not in ordered:
            # The power switch is the last resort: it switches the device hard.
            ordered.append(self._power)
        for entity_id in ordered:
            if not self._commandable(entity_id):
                continue
            call = translate(
                self._platform, entity_id, service, data, self.hass.states.get(entity_id)
            )
            if call is None:
                continue
            try:
                await self._async_call(entity_id, *call, context=context)
            except Exception as ex:  # noqa: BLE001 - any failure moves on to the next source
                timed_out = timed_out or isinstance(ex, TimeoutError)
                reason = str(ex) or type(ex).__name__
                failures.append(f"{entity_id}: {reason}")
                self._suspects[entity_id] = time.monotonic() + SUSPECT_COOLDOWN
                self._record_failover(entity_id, reason)
                continue
            self._suspects.pop(entity_id, None)
            self._after_success(entity_id, call, data, timed_out=timed_out)
            return
        if not failures:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_source")
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="all_failed",
            translation_placeholders={"failures": "; ".join(failures)},
        )

    async def _async_power_up(self, context: Context | None) -> bool:
        """Switch the power on if it is off and no source is reachable; wait for one.

        Return whether a source is reachable afterwards (or the power did not
        need switching), so the command can go to it with all its settings.
        """
        power = self._power
        if power is None or any(self._commandable(e) for e in self._sources):
            return True
        state = self.hass.states.get(power)
        if state is None or state.state != "off":
            return True
        _LOGGER.debug("%s: switching on %s and waiting for the device", self.entity_id, power)
        await self.hass.services.async_call(
            power.split(".", 1)[0],
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: power},
            blocking=True,
            context=context,
        )
        came_up = asyncio.Event()

        @callback
        def _check(_event: Event[EventStateChangedData] | None = None) -> None:
            if any(self._commandable(e) for e in self._sources):
                came_up.set()

        unsubscribe = async_track_state_change_event(self.hass, list(self._sources), _check)
        try:
            _check()
            async with asyncio.timeout(self._power_on_timeout):
                await came_up.wait()
        except TimeoutError:
            _LOGGER.info(
                "%s: no source came up within %g s of switching on %s",
                self.entity_id,
                self._power_on_timeout,
                power,
            )
            return False
        finally:
            unsubscribe()
        return True

    async def _async_call(
        self,
        entity_id: str,
        domain: str,
        service: str,
        data: dict[str, Any],
        *,
        context: Context | None,
    ) -> None:
        wanted = _wanted_state(service)
        # Only a state reached during the call shows the call worked.
        already = wanted is not None and self._reached(entity_id, on=wanted)
        try:
            async with asyncio.timeout(self._command_timeout):
                await self.hass.services.async_call(
                    domain,
                    service,
                    {**data, ATTR_ENTITY_ID: entity_id},
                    blocking=True,
                    context=context,
                )
        except TimeoutError:
            # The timeout also covers the refresh a polling source does after
            # the command; if the source already shows the result, it worked.
            if wanted is None or already or not self._reached(entity_id, on=wanted):
                raise
        if wanted is not None and self._verify_timeout > 0:
            await self._async_wait_for(entity_id, on=wanted)

    def _reached(self, entity_id: str, *, on: bool) -> bool:
        """Return whether the source shows the commanded on/off state.

        A device switched off may drop out entirely (a TV losing its network),
        so ``unavailable`` counts as off.
        """
        state = self.hass.states.get(entity_id)
        if state is None:
            return False
        if state.state == STATE_UNAVAILABLE:
            return not on
        return state.state != STATE_UNKNOWN and is_on(state) == on

    async def _async_wait_for(self, entity_id: str, *, on: bool) -> None:
        """Wait until *entity_id* is on (or off); raise if it is not in time."""
        reached = asyncio.Event()

        @callback
        def _check(_event: Event[EventStateChangedData] | None = None) -> None:
            if self._reached(entity_id, on=on):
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
    def _after_success(
        self,
        entity_id: str,
        call: tuple[str, str, dict[str, Any]],
        requested: Mapping[str, Any],
        *,
        timed_out: bool,
    ) -> None:
        """Note what the successful route did, and guard against late acts of timed-out ones."""
        _domain, service, sent = call
        wanted = _wanted_state(service)
        dropped = {k for k in requested if k != ATTR_ENTITY_ID} - set(sent)
        if dropped:
            _LOGGER.info(
                "%s: %s can only switch on and off; %s not applied",
                self.entity_id,
                entity_id,
                ", ".join(sorted(dropped)),
            )
        # A source that timed out may still carry out its command later (a
        # sync integration's thread cannot be cancelled). For a while, put the
        # commanded power state back if the device flips away from it.
        self._guard = (
            _Guard(wanted, entity_id, time.monotonic() + 2 * self._command_timeout)
            if timed_out and wanted is not None
            else None
        )

    @callback
    def _check_guard(self, entity_id: str, new: State | None) -> None:
        guard = self._guard
        if guard is None or entity_id != guard.winner or new is None:
            return
        if time.monotonic() >= guard.until:
            self._guard = None
            return
        if new.state in _NO_STATE or is_on(new) == guard.on:
            return
        self._guard = None  # put it back once, then leave the device alone
        _LOGGER.warning(
            "%s: %s turned %s after a timed-out command; restoring %s",
            self.entity_id,
            entity_id,
            "on" if is_on(new) else "off",
            "on" if guard.on else "off",
        )
        self.hass.async_create_task(
            self.async_forward(SERVICE_TURN_ON if guard.on else SERVICE_TURN_OFF),
            f"{DOMAIN} restore {self.entity_id}",
        )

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


def _capabilities_changed(old: State | None, new: State) -> bool:
    """Return whether a source started reporting, or changed what it supports."""
    if new.state in _NO_STATE:
        return False
    if old is None or old.state in _NO_STATE:
        return True
    return any(old.attributes.get(k) != new.attributes.get(k) for k in _CAPABILITY_KEYS)


def _wanted_state(service: str) -> bool | None:
    """Return the on/off state *service* leads to, or None if it is not a power command."""
    if service == SERVICE_TURN_ON:
        return True
    if service == SERVICE_TURN_OFF:
        return False
    return None
