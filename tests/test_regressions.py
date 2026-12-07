"""Regression tests for the findings of the first audit."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er

from custom_components.entity_failover.const import (
    CONF_COMMAND_TIMEOUT,
    CONF_VERIFY_TIMEOUT,
    DOMAIN,
)
from custom_components.entity_failover.entity import is_on

from .conftest import SyntheticSwitch, add
from .test_failover import call, create

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


async def pair(hass: HomeAssistant, name: str) -> tuple[SyntheticSwitch, SyntheticSwitch, str]:
    """Create a failover switch over two synthetic switches; return them and its entity ID."""
    first, second = SyntheticSwitch(f"{name} A"), SyntheticSwitch(f"{name} B")
    await add(hass, first, second)
    slug = name.lower().replace(" ", "_")
    result = await create(hass, name, f"switch.{slug}_a", f"switch.{slug}_b")
    assert result["type"] == "create_entry", result
    return first, second, f"switch.{slug}"


async def options(hass: HomeAssistant, entity_id: str, **values: Any) -> None:
    """Save the options of the entry behind *entity_id*."""
    registered = er.async_get(hass).async_get(entity_id)
    assert registered is not None
    assert registered.config_entry_id is not None
    entry = hass.config_entries.async_get_entry(registered.config_entry_id)
    assert entry is not None
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    data = {
        "sources": hass.states.get(entity_id).attributes["sources"],
        CONF_COMMAND_TIMEOUT: 45,
        CONF_VERIFY_TIMEOUT: 0,
        **values,
    }
    result = await hass.config_entries.options.async_configure(flow["flow_id"], data)
    assert result["type"] == "create_entry", result
    await hass.async_block_till_done()


async def test_sources_only_change_reloads(hass: HomeAssistant) -> None:
    """Finding 1: changing only the sources in Configure did not take effect."""
    _first, _second, entity_id = await pair(hass, "Opt")
    third = SyntheticSwitch("Opt C")
    await add(hass, third)
    await options(hass, entity_id)  # first save: the options themselves change
    await options(hass, entity_id, sources=["switch.opt_c", "switch.opt_b"])
    assert hass.states.get(entity_id).attributes["sources"] == ["switch.opt_c", "switch.opt_b"]


async def test_failed_source_is_passed_over(hass: HomeAssistant) -> None:
    """Finding 2: toggles kept turning on, because the state followed the failing source."""
    first, second, entity_id = await pair(hass, "Tog")
    first.mode = "fail"
    for _ in range(3):
        await call(hass, "toggle", entity_id)
    assert [name for name, _ in second.calls] == ["on", "off", "on"]
    assert hass.states.get(entity_id).state == STATE_ON
    # The failing source was tried once, then left alone.
    assert len(first.calls) == 1
    assert hass.states.get(entity_id).attributes["active_entity_id"] == "switch.tog_b"


async def test_suspect_source_returns_when_it_moves(hass: HomeAssistant) -> None:
    """A failed source is trusted again once its state changes."""
    first, _second, entity_id = await pair(hass, "Back")
    first.mode = "fail"
    await call(hass, "turn_on", entity_id)
    first.mode = None
    first._attr_is_on = True
    first.async_write_ha_state()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).attributes["active_entity_id"] == "switch.back_a"


async def test_tv_dropping_off_is_not_a_failure(hass: HomeAssistant) -> None:
    """Finding 4: a TV that goes unavailable when off also had its socket switched off."""
    tv, socket, entity_id = await pair(hass, "Tele")
    tv._attr_is_on = socket._attr_is_on = True
    tv.async_write_ha_state()
    socket.async_write_ha_state()
    await options(hass, entity_id, **{CONF_VERIFY_TIMEOUT: 1})
    tv.mode = "drop"
    await call(hass, "turn_off", entity_id)
    assert socket.calls == []


def test_media_player_states() -> None:
    """Finding 4: a media player in standby is off, not on."""
    assert is_on(State("media_player.tv", "playing"))
    assert is_on(State("media_player.tv", "idle"))
    assert not is_on(State("media_player.tv", "standby"))
    assert not is_on(State("media_player.tv", STATE_OFF))
    assert is_on(State("switch.socket", STATE_ON))


async def test_slow_answer_after_acting_is_success(hass: HomeAssistant) -> None:
    """Finding 5: a source that acted but answered late got its command repeated elsewhere."""
    first, second, entity_id = await pair(hass, "Late")
    await options(hass, entity_id, **{CONF_COMMAND_TIMEOUT: 1})
    first.mode = "late"
    await call(hass, "turn_on", entity_id)
    assert second.calls == []
    assert "last_failover" not in hass.states.get(entity_id).attributes


async def test_queued_power_commands_are_superseded(hass: HomeAssistant) -> None:
    """Finding 6: queued presses all replayed the full timeout; only the newest matters."""
    first, second, entity_id = await pair(hass, "Queue")
    await options(hass, entity_id, **{CONF_COMMAND_TIMEOUT: 1})
    first.mode = "hang"
    running = hass.async_create_task(call(hass, "turn_on", entity_id))
    await asyncio.sleep(0.2)
    queued = [
        hass.async_create_task(call(hass, service, entity_id))
        for service in ("turn_off", "turn_on")
    ]
    await asyncio.gather(running, *queued)
    # The first command failed over; "off" was superseded by the last "on".
    assert [name for name, _ in second.calls] == ["on", "on"]


async def test_reload_cancels_a_running_command(hass: HomeAssistant) -> None:
    """Finding 7: a command running during a reload acted after the newer entity's command."""
    first, second, entity_id = await pair(hass, "Reload")
    await options(hass, entity_id, **{CONF_COMMAND_TIMEOUT: 2})
    first.mode = "hang"
    old = hass.async_create_task(call(hass, "turn_on", entity_id))
    await asyncio.sleep(0.3)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(asyncio.CancelledError):
        await old
    await asyncio.sleep(2.2)
    assert second.calls == []


async def test_unknown_source_takes_commands(hass: HomeAssistant) -> None:
    """Finding 10: an optimistic source without a known state never got commands."""
    first, second, entity_id = await pair(hass, "Opti")
    first._attr_is_on = None  # unknown, as an optimistic switch after a restart
    first.async_write_ha_state()
    await hass.async_block_till_done()
    await call(hass, "turn_on", entity_id)
    assert first.calls == [("on", {})]
    assert second.calls == []


async def test_late_act_of_a_timed_out_source_is_undone(hass: HomeAssistant) -> None:
    """Finding 3: a timed-out source acting later turned the device back on."""
    first, second, entity_id = await pair(hass, "Guard")
    await options(hass, entity_id, **{CONF_COMMAND_TIMEOUT: 1})
    first.mode = "hang"
    await call(hass, "turn_off", entity_id)
    assert [name for name, _ in second.calls] == ["off"]
    # The device turns on by itself, as when the abandoned command lands late.
    second._attr_is_on = True
    second.async_write_ha_state()
    await hass.async_block_till_done()
    assert [name for name, _ in second.calls] == ["off", "off"]
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_command_context_survives_a_slow_failover(hass: HomeAssistant) -> None:
    """Finding 11: the fallback call lost the caller's context."""
    first, _second, entity_id = await pair(hass, "Ctx")
    first.mode = "fail"
    from homeassistant.core import Context  # noqa: PLC0415 - test-local

    context = Context()
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True, context=context
    )
    assert hass.states.get("switch.ctx_b").context.parent_id == context.id or (
        hass.states.get("switch.ctx_b").context.id == context.id
    )


async def test_unavailable_count_is_shown(hass: HomeAssistant) -> None:
    """With every source unavailable, the entity is unavailable."""
    first, second, entity_id = await pair(hass, "Gone")
    first.set_up(up=False)
    second.set_up(up=False)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
