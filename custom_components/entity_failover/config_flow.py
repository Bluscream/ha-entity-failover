"""Set up a failover entity from an ordered list of sources."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import probatio as vol
from homeassistant.components.climate.const import ATTR_TARGET_TEMP_STEP
from homeassistant.components.climate.const import DATA_COMPONENT as CLIMATE_COMPONENT
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_NAME, STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.util.unit_conversion import TemperatureConverter

from .capabilities import climate_capabilities, light_capabilities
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
    PLATFORMS,
    POWER_DOMAINS,
    SOURCE_DOMAINS,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.core import HomeAssistant

_MIN_SOURCES = 2
BETTER_THERMOSTAT_URL = "https://better-thermostat.org/"
_ALL_SOURCE_DOMAINS = sorted(ON_OFF_DOMAINS | {"climate"})
#: Error keys, see strings.json.
_TOO_FEW_SOURCES = "too_few_sources"
_SAME_SOURCE = "same_source"
_FAILOVER_SOURCE = "failover_source"
_ALREADY_CONFIGURED = "already_configured"
_SOURCE_UNAVAILABLE = "source_unavailable"
_NO_COMMON_MODES = "no_common_modes"
_NO_NATIVE_SOURCE = "no_native_source"
_POWER_INVALID = "power_invalid"
_POWER_IS_SOURCE = "power_is_source"
_DISABLED_SOURCE = "disabled_source"
_EMPTY_NAME = "empty_name"


class SourceError(Exception):
    """The chosen sources cannot form a failover entity; the message is the error key."""


def platform_for(first_source: str) -> str:
    """Return the failover entity's type: that of the first source, or switch for other on/off types."""
    domain = first_source.split(".", 1)[0]
    return domain if domain in PLATFORMS else Platform.SWITCH


def build_data(
    hass: HomeAssistant,
    entity_ids: list[str],
    *,
    platform: str | None = None,
    exclude_entry: str | None = None,
    power: str | None = None,
) -> dict[str, Any]:
    """Validate the ordered sources and return the entry data; raise SourceError otherwise.

    *power* is an optional relay or socket that powers the device.
    """
    registry = er.async_get(hass)
    resolved = [er.async_resolve_entity_id(registry, entity_id) for entity_id in entity_ids]
    # An ID that is well-formed but names nothing resolves to itself; drop it.
    sources = [
        entity_id
        for entity_id in resolved
        if entity_id is not None
        and (hass.states.get(entity_id) is not None or registry.async_get(entity_id) is not None)
    ]
    if len(sources) != len(entity_ids) or len(sources) < _MIN_SOURCES:
        raise SourceError(_TOO_FEW_SOURCES)
    if len(set(sources)) != len(sources):
        raise SourceError(_SAME_SOURCE)
    platform = platform or platform_for(sources[0])
    if any(entity_id.split(".", 1)[0] not in SOURCE_DOMAINS[platform] for entity_id in sources):
        msg = f"wrong_type_{platform}"
        raise SourceError(msg)
    if platform != Platform.SWITCH and not any(e.split(".", 1)[0] == platform for e in sources):
        # Without one, a light would silently lose brightness and colour.
        raise SourceError(_NO_NATIVE_SOURCE)
    references = [_source_reference(registry, entity_id) for entity_id in sources]
    edited: ConfigEntry | None = None
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.entry_id == exclude_entry:
            edited = entry
        elif entry.data[CONF_SOURCES] == references:
            raise SourceError(_ALREADY_CONFIGURED)
    data: dict[str, Any] = {
        CONF_SOURCES: references,
        CONF_PLATFORM: platform,
        CONF_CAPABILITIES: _capabilities_or_known(hass, platform, sources, edited),
    }
    if power:
        data[CONF_POWER] = _power_reference(hass, power, sources)
    return data


def _source_reference(registry: er.EntityRegistry, entity_id: str) -> str:
    """Check one source; return how to store it (its registry ID, which survives renames)."""
    registered = registry.async_get(entity_id)
    if registered is None:
        return entity_id
    if registered.platform == DOMAIN:
        raise SourceError(_FAILOVER_SOURCE)
    if registered.disabled_by is not None:
        raise SourceError(_DISABLED_SOURCE)
    return registered.id


def _capabilities_or_known(
    hass: HomeAssistant, platform: str, sources: list[str], edited: ConfigEntry | None
) -> dict[str, Any]:
    """Read the shared controls, or keep an edited entry's while its sources are unreachable.

    A device behind a relay that is off is unreachable; changing other
    settings meanwhile must not need it, as long as its sources stay the same.
    """
    try:
        return capabilities_for(hass, platform, sources)
    except SourceError as ex:
        if (
            str(ex) != _SOURCE_UNAVAILABLE
            or edited is None
            or _native(platform, current_sources(hass, edited)) != _native(platform, sources)
        ):
            raise
        known: dict[str, Any] = edited.data[CONF_CAPABILITIES]
        return known


def _native(platform: str, sources: list[str]) -> set[str]:
    """Return the sources of the entity's own type, the ones its controls come from."""
    return {entity_id for entity_id in sources if entity_id.split(".", 1)[0] == platform}


def _power_reference(hass: HomeAssistant, power: str, sources: list[str]) -> str:
    """Validate the power switch; return how to store it (its registry ID if it has one)."""
    registry = er.async_get(hass)
    entity_id = er.async_resolve_entity_id(registry, power)
    registered = registry.async_get(entity_id) if entity_id else None
    if (
        entity_id is None
        or (hass.states.get(entity_id) is None and registered is None)
        or entity_id.split(".", 1)[0] not in POWER_DOMAINS
        or (registered is not None and registered.platform == DOMAIN)
    ):
        raise SourceError(_POWER_INVALID)
    if entity_id in sources:
        raise SourceError(_POWER_IS_SOURCE)
    return registered.id if registered else entity_id


def capabilities_for(hass: HomeAssistant, platform: str, sources: list[str]) -> dict[str, Any]:
    """Read the shared controls from the sources of the entity's own type."""
    native = [entity_id for entity_id in sources if entity_id.split(".", 1)[0] == platform]
    states = [hass.states.get(entity_id) for entity_id in native]
    if platform == Platform.SWITCH:
        return {}
    # Their limits are only known while they report; on/off sources need nothing.
    if any(state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) for state in states):
        raise SourceError(_SOURCE_UNAVAILABLE)
    attributes: list[Mapping[str, Any]] = [
        state.attributes for state in states if state is not None
    ]
    if platform == Platform.LIGHT:
        return light_capabilities(attributes)
    unit = hass.config.units.temperature_unit
    converted = [
        _step_in_unit(hass, entity_id, attrs, unit)
        for entity_id, attrs in zip(native, attributes, strict=True)
    ]
    capabilities = climate_capabilities(converted, unit)
    if capabilities is None:
        raise SourceError(_NO_COMMON_MODES)
    return capabilities


def _step_in_unit(
    hass: HomeAssistant, entity_id: str, attributes: Mapping[str, Any], unit: str
) -> Mapping[str, Any]:
    """Return *attributes* with the target temperature step in Home Assistant's unit.

    A thermostat's limits appear in Home Assistant's unit, but its step in the
    thermostat's own: a 1 °F step on a Celsius system is about 0.56 °C.
    """
    step = attributes.get(ATTR_TARGET_TEMP_STEP)
    entity = hass.data[CLIMATE_COMPONENT].get_entity(entity_id) if step else None
    native = getattr(entity, "native_temperature_unit", None) if entity else None
    if not step or native is None or native == unit:
        return attributes
    converted = TemperatureConverter.convert(
        float(step), native, unit
    ) - TemperatureConverter.convert(0.0, native, unit)
    return {**attributes, ATTR_TARGET_TEMP_STEP: round(abs(converted), 3)}


def _sources_selector() -> selector.EntitySelector:
    return selector.EntitySelector(
        selector.EntitySelectorConfig(domain=_ALL_SOURCE_DOMAINS, multiple=True, reorder=True)
    )


class EntityFailoverConfigFlow(ConfigFlow, domain=DOMAIN):
    """Choose a name and the sources in the order they are tried."""

    VERSION = 1

    _title: str
    _data: dict[str, Any]

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> EntityFailoverOptionsFlow:  # noqa: ARG004 - HA signature
        """Return the timeouts flow."""
        return EntityFailoverOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Create a failover entity."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                if not user_input[CONF_NAME].strip():
                    raise SourceError(_EMPTY_NAME)  # noqa: TRY301 - same handling as the others
                data = build_data(
                    self.hass, user_input[CONF_SOURCES], power=user_input.get(CONF_POWER)
                )
            except SourceError as ex:
                errors["base"] = str(ex)
            else:
                self._title = user_input[CONF_NAME].strip()
                self._data = data
                if data[CONF_PLATFORM] == Platform.CLIMATE:
                    return await self.async_step_thermostat()
                return self.async_create_entry(title=self._title, data=data)
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME): selector.TextSelector(),
                vol.Required(CONF_SOURCES): _sources_selector(),
                vol.Optional(CONF_POWER): _power_selector(),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )

    async def async_step_thermostat(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Point to Better Thermostat, which suits most thermostat setups better."""
        if user_input is not None:
            return self.async_create_entry(title=self._title, data=self._data)
        return self.async_show_form(
            step_id="thermostat",
            description_placeholders={"better_thermostat": BETTER_THERMOSTAT_URL},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the sources; the entity and its type stay."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                data = build_data(
                    self.hass,
                    user_input[CONF_SOURCES],
                    platform=entry.data[CONF_PLATFORM],
                    exclude_entry=entry.entry_id,
                    power=user_input.get(CONF_POWER),
                )
            except SourceError as ex:
                errors["base"] = str(ex)
            else:
                return self.async_update_reload_and_abort(entry, data=data)
        schema = vol.Schema(
            {
                vol.Required(CONF_SOURCES): _sources_selector(),
                vol.Optional(CONF_POWER): _power_selector(),
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or _current(self.hass, entry)
            ),
            errors=errors,
        )


def current_sources(hass: HomeAssistant, entry: ConfigEntry) -> list[str]:
    """Return the entry's sources as entity IDs, in order."""
    registry = er.async_get(hass)
    resolved = (er.async_resolve_entity_id(registry, ref) for ref in entry.data[CONF_SOURCES])
    return [entity_id for entity_id in resolved if entity_id]


def _current(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Return the entry's sources and power switch, as the forms show them."""
    values: dict[str, Any] = {CONF_SOURCES: current_sources(hass, entry)}
    if (reference := entry.data.get(CONF_POWER)) and (
        power := er.async_resolve_entity_id(er.async_get(hass), reference)
    ):
        values[CONF_POWER] = power
    return values


def _power_selector() -> selector.EntitySelector:
    return selector.EntitySelector(selector.EntitySelectorConfig(domain=list(POWER_DOMAINS)))


class EntityFailoverOptionsFlow(OptionsFlow):
    """Change the sources and how long each gets before the next one is tried."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the sources and the timeouts."""
        entry = self.config_entry
        errors: dict[str, str] = {}
        if user_input is not None:
            options = dict(user_input)
            sources = options.pop(CONF_SOURCES)
            power = options.pop(CONF_POWER, None)
            try:
                data = build_data(
                    self.hass,
                    sources,
                    platform=entry.data[CONF_PLATFORM],
                    exclude_entry=entry.entry_id,
                    power=power,
                )
            except SourceError as ex:
                errors["base"] = str(ex)
            else:
                # Sources (entry data) and timeouts change in one update, so the
                # entry's update listener reloads it once.
                self.hass.config_entries.async_update_entry(entry, data=data, options=options)
                return self.async_create_entry(data=options)
        schema = vol.Schema(
            {
                vol.Required(CONF_SOURCES): _sources_selector(),
                vol.Optional(CONF_POWER): _power_selector(),
                vol.Required(
                    CONF_POWER_ON_TIMEOUT, default=DEFAULT_POWER_ON_TIMEOUT
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=300,
                        step=1,
                        unit_of_measurement="s",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_COMMAND_TIMEOUT, default=DEFAULT_COMMAND_TIMEOUT
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=300,
                        step=1,
                        unit_of_measurement="s",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_VERIFY_TIMEOUT, default=DEFAULT_VERIFY_TIMEOUT
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0,
                        max=300,
                        step=1,
                        unit_of_measurement="s",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        suggested = user_input or {**entry.options, **_current(self.hass, entry)}
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )
