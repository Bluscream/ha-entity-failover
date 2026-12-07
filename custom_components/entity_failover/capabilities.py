"""Work out the controls the sources have in common, from their public state."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.climate import ClimateEntityFeature, HVACMode
from homeassistant.components.light import (
    ColorMode,
    LightEntityFeature,
    brightness_supported,
    color_supported,
    color_temp_supported,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

CLIMATE_FEATURES = (
    ClimateEntityFeature.TARGET_TEMPERATURE
    | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    | ClimateEntityFeature.TURN_ON
    | ClimateEntityFeature.TURN_OFF
)


def light_capabilities(lights: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Return the color modes and features all *lights* share.

    Colour is offered as HS, which Home Assistant translates for every light.
    Sources that are not lights (a socket, say) only switch on and off and
    are left out; with no lights at all the entity is on/off only.
    """
    mode_sets = [set(light.get("supported_color_modes") or ()) for light in lights]
    caps: dict[str, Any] = {}
    modes: list[ColorMode] = []
    if mode_sets and all(color_supported(m) for m in mode_sets):
        modes.append(ColorMode.HS)
    if mode_sets and all(color_temp_supported(m) for m in mode_sets):
        limits = _overlap(lights, "min_color_temp_kelvin", "max_color_temp_kelvin")
        if limits is not None:
            caps["min_color_temp_kelvin"], caps["max_color_temp_kelvin"] = limits
            modes.append(ColorMode.COLOR_TEMP)
    if not modes:
        dimmable = bool(mode_sets) and all(brightness_supported(m) for m in mode_sets)
        modes.append(ColorMode.BRIGHTNESS if dimmable else ColorMode.ONOFF)
    caps["supported_color_modes"] = [str(mode) for mode in modes]
    # Transitions are offered if any light has them: a source without them
    # gets the command without the transition, rather than nobody getting it.
    features = LightEntityFeature(0)
    for light in lights:
        features |= LightEntityFeature(light.get("supported_features", 0))
    caps["supported_features"] = int(features & LightEntityFeature.TRANSITION)
    return caps


def climate_capabilities(climates: Sequence[Mapping[str, Any]], unit: str) -> dict[str, Any] | None:
    """Return the modes and target range all *climates* share, or None without a common mode."""
    shared = set(HVACMode)
    for climate in climates:
        shared &= set(climate.get("hvac_modes") or ())
    modes = [str(mode) for mode in HVACMode if mode in shared]
    if not modes:
        return None
    features = CLIMATE_FEATURES
    for climate in climates:
        features &= ClimateEntityFeature(climate.get("supported_features", 0))
    caps: dict[str, Any] = {"hvac_modes": modes, "unit": unit}
    if (limits := _overlap(climates, "min_temp", "max_temp")) is None:
        features &= ~(
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        )
    else:
        caps["min_temp"], caps["max_temp"] = limits
        if step := max(climate.get("target_temp_step") or 0 for climate in climates):
            caps["target_temp_step"] = step
    caps["supported_features"] = int(features)
    return caps


def _overlap(
    states: Sequence[Mapping[str, Any]], low: str, high: str
) -> tuple[float, float] | None:
    """Return the range every state allows, or None if one lacks it or they do not overlap."""
    if not states or any(s.get(low) is None or s.get(high) is None for s in states):
        return None
    # Values keep their type: Kelvin limits are integers, temperatures floats.
    minimum: float = max(s[low] for s in states)
    maximum: float = min(s[high] for s in states)
    return (minimum, maximum) if minimum <= maximum else None
