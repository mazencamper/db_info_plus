"""Tests for the data fetching control (master switch + per-route switch)."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from custom_components.db_info_plus.const import CONF_CONNECTION_TYPE, CONF_DESTINATION, CONF_START, CONNECTION_ALL, DOMAIN
from custom_components.db_info_plus.control import get_control

from .test_planner import TZ, _journey, _setup

ROUTE_DATA = {"journeys": {0: {"Name": "RE 1", "Departure Time": "2026-12-09T10:00:00+01:00"}}}


async def _route(hass: HomeAssistant, title="Home -> Work"):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        data={CONF_START: "zone.home", CONF_DESTINATION: "zone.work", CONF_CONNECTION_TYPE: CONNECTION_ALL},
        options={},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.asyncio
async def test_master_switch_pauses_routes_and_monitoring(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    freezer.move_to(datetime(2026, 12, 9, 9, 0, tzinfo=TZ))  # Wednesday
    mock = AsyncMock(return_value=ROUTE_DATA)
    with patch("custom_components.db_info_plus.coordinator.get_trip_info", new=mock):
        planner_entry = await _setup(hass)
        route = await _route(hass)
    coordinator = route.runtime_data
    planner = planner_entry.runtime_data
    assert mock.await_count == 1  # first refresh at start-up
    assert coordinator.update_interval is not None

    # pin a trip so the planner has something to monitor
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base)}}):
        await planner.async_search("Home", "Work", base, False)
    await planner.async_pin(1)
    await hass.async_block_till_done()

    # master switch off
    assert hass.states.get("switch.fahrtplaner_datenabruf").state == "on"
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.fahrtplaner_datenabruf"}, blocking=True)
    await hass.async_block_till_done()
    assert get_control(hass).master is False
    assert coordinator.update_interval is None
    assert hass.states.get("switch.fahrtplaner_datenabruf").state == "off"
    assert hass.states.get("sensor.fahrtplaner_einstellungen").attributes["fetching"] is False
    assert hass.states.get("sensor.fahrt_1").attributes["paused"] is True
    assert hass.states.get("sensor.home_work_verbindung_1").attributes["paused"] is True

    # a scheduled refresh that still fires does not download anything
    with patch("custom_components.db_info_plus.coordinator.get_trip_info", new=mock):
        await coordinator.async_refresh()
    assert mock.await_count == 1

    # monitoring is off: even inside the window nothing is fetched
    freezer.move_to(datetime(2026, 12, 9, 10, 30, tzinfo=TZ))
    with patch("custom_components.db_info_plus.planner.get_trip_info", new=AsyncMock()) as live:
        await planner._async_tick(None)
    live.assert_not_awaited()

    # the refresh button still works while paused
    with patch("custom_components.db_info_plus.coordinator.get_trip_info", new=mock):
        await hass.services.async_call("button", "press", {"entity_id": "button.home_work_aktualisieren"}, blocking=True)
    assert mock.await_count == 2

    # master back on: routes refresh right away, monitoring checks right away
    with patch("custom_components.db_info_plus.coordinator.get_trip_info", new=mock), patch(
        "custom_components.db_info_plus.planner.get_trip_info", new=AsyncMock(return_value={"journeys": {0: _journey(base)}})
    ) as live:
        await hass.services.async_call(DOMAIN, "set_settings", {"fetching": True}, blocking=True)
        await hass.async_block_till_done()
    assert mock.await_count == 3
    assert live.await_count >= 1
    assert coordinator.update_interval is not None
    assert hass.states.get("sensor.fahrt_1").attributes["paused"] is False


@pytest.mark.asyncio
async def test_route_switch_and_service(hass: HomeAssistant):
    await hass.config.async_set_time_zone("Europe/Berlin")
    hass.states.async_set("zone.home", "0", {"latitude": 51.4, "longitude": 6.8, "friendly_name": "Home"})
    hass.states.async_set("zone.work", "0", {"latitude": 51.5, "longitude": 6.7, "friendly_name": "Work"})
    mock = AsyncMock(return_value=ROUTE_DATA)
    with patch("custom_components.db_info_plus.coordinator.get_trip_info", new=mock):
        one = await _route(hass, "Home -> Work")
        two = await _route(hass, "Work -> Home")

    switch = "switch.home_work_update_automatically"
    assert hass.states.get(switch).state == "on"
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    await hass.async_block_till_done()
    assert one.runtime_data.update_interval is None
    assert two.runtime_data.update_interval is not None
    assert hass.states.get(switch).state == "off"

    # service by route title, toggle back on
    with patch("custom_components.db_info_plus.coordinator.get_trip_info", new=mock):
        await hass.services.async_call(DOMAIN, "set_fetching", {"route": "home -> work"}, blocking=True)
        await hass.async_block_till_done()
    assert one.runtime_data.update_interval is not None
    assert hass.states.get(switch).state == "on"

    # master off via service affects both, route switches keep their own value
    await hass.services.async_call(DOMAIN, "set_fetching", {"fetching": "off"}, blocking=True)
    await hass.async_block_till_done()
    assert one.runtime_data.update_interval is None and two.runtime_data.update_interval is None
    assert hass.states.get(switch).state == "on"
    assert hass.states.get(switch).attributes["master_on"] is False

    # state survives a reload of the store
    control = get_control(hass)
    await control.async_flush()
    from custom_components.db_info_plus.control import FetchControl

    again = FetchControl(hass)
    await again.async_load()
    assert again.master is False
