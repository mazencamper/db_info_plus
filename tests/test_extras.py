"""Arrival / no-data alerts, persisted monitoring state, logbook, diagnostics, reconfigure."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.db_info_plus.const import (
    CONF_CONNECTION_TYPE, CONF_DESTINATION, CONF_START, CONNECTION_ALL, DOMAIN, EVENT_ALERT,
)
from custom_components.db_info_plus.diagnostics import async_get_config_entry_diagnostics
from custom_components.db_info_plus.planner import Planner

from .test_planner import TZ, _journey, _setup


async def _pinned(hass, freezer, at=(10, 30)):
    freezer.move_to(datetime(2026, 12, 9, *at, tzinfo=TZ))
    entry = await _setup(hass)
    planner = entry.runtime_data
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base)}}):
        await planner.async_search("Home", "Work", base, False)
    await planner.async_pin(1, lead=10)
    await hass.async_block_till_done()
    return entry, planner, base, next(iter(planner.trips.values()))


@pytest.mark.asyncio
async def test_arrival_alert(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    entry, planner, base, trip = await _pinned(hass, freezer)
    events = async_capture_events(hass, EVENT_ALERT)
    planner._apply(trip, base, _journey(base), _journey(base), None)
    planner._apply(trip, base, _journey(base), _journey(base, delay2=1), None)   # 1 min: nothing
    await hass.async_block_till_done()
    assert not [e for e in events if "arrival" in e.data["kinds"]]
    planner._apply(trip, base, _journey(base), _journey(base, delay2=4), None)   # arrival 12:03 -> 12:07
    await hass.async_block_till_done()
    ev = events[-1].data
    assert "arrival" in ev["kinds"]
    assert "Ankunft jetzt um 12:07 statt 12:03." in ev["speech"]
    assert "🏁 Ankunft jetzt 12:07 (geplant 12:03)" in ev["message"]
    planner._apply(trip, base, _journey(base), _journey(base, delay2=5), None)   # +1 since last alert
    await hass.async_block_till_done()
    assert len([e for e in events if "arrival" in e.data["kinds"]]) == 1
    planner._apply(trip, base, _journey(base), _journey(base), None)             # back on time
    await hass.async_block_till_done()
    assert "Ankunft wieder pünktlich um 12:03." in events[-1].data["speech"]


@pytest.mark.asyncio
async def test_no_live_data_alert(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    entry, planner, base, trip = await _pinned(hass, freezer)
    events = async_capture_events(hass, EVENT_ALERT)
    planner._apply(trip, base, _journey(base), _journey(base), None)
    for _ in range(2):
        planner._apply(trip, base, _journey(base), None, "timeout")
    await hass.async_block_till_done()
    assert not events
    planner._apply(trip, base, _journey(base), None, "timeout")                   # third failure
    await hass.async_block_till_done()
    assert events[-1].data["kinds"] == ["no_data"]
    assert events[-1].data["speech"] == "Achtung. Für deine Fahrt mit Bus 919 um 11:30 kommen gerade keine Live-Daten."
    planner._apply(trip, base, _journey(base), None, "timeout")                   # only once
    await hass.async_block_till_done()
    assert len(events) == 1
    planner._apply(trip, base, _journey(base), _journey(base), None)             # back
    await hass.async_block_till_done()
    assert events[-1].data["kinds"] == ["data_ok"]
    assert "Live-Daten für deine Fahrt mit Bus 919 um 11:30 sind wieder da" in events[-1].data["speech"]


@pytest.mark.asyncio
async def test_restart_does_not_repeat_alerts(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    entry, planner, base, trip = await _pinned(hass, freezer)
    events = async_capture_events(hass, EVENT_ALERT)
    planner._apply(trip, base, _journey(base), _journey(base, delay1=4), None)
    await hass.async_block_till_done()
    assert len(events) == 1
    await planner.async_flush()

    again = Planner(hass, entry)          # what a restart loads
    await again.async_load()
    assert trip["id"] in again.live
    again._apply(trip, base, _journey(base), _journey(base, delay1=4), None)
    await hass.async_block_till_done()
    assert len(events) == 1


@pytest.mark.asyncio
async def test_logbook_and_diagnostics(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    entry, planner, base, trip = await _pinned(hass, freezer)
    events = async_capture_events(hass, EVENT_ALERT)
    planner._apply(trip, base, _journey(base), _journey(base, delay1=4), None)
    await hass.async_block_till_done()
    assert events[-1].data["entity_id"] == "sensor.fahrt_1"

    from custom_components.db_info_plus import logbook

    described = {}
    logbook.async_describe_events(hass, lambda domain, event, fn: described.setdefault(event, fn))
    out = described[EVENT_ALERT](events[-1])
    assert out["entity_id"] == "sensor.fahrt_1"
    assert "+4 min" in out["message"]

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["planner"]["trips"][0]["start"] == "**REDACTED**"
    assert "journey" not in diag["planner"]["live"][trip["id"]]
    assert diag["control"]["master"] is True


@pytest.mark.asyncio
async def test_reconfigure_route(hass: HomeAssistant):
    await hass.config.async_set_time_zone("Europe/Berlin")
    for zid, lat in (("zone.home", 51.4), ("zone.work", 51.5), ("zone.gym", 51.6)):
        hass.states.async_set(zid, "0", {"latitude": lat, "longitude": 6.8, "friendly_name": zid.split(".")[1].title()})
    entry = MockConfigEntry(
        domain=DOMAIN, title="Home -> Work", unique_id="zone.home::zone.work",
        data={CONF_START: "zone.home", CONF_DESTINATION: "zone.work", CONF_CONNECTION_TYPE: CONNECTION_ALL},
        options={},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.db_info_plus.coordinator.get_trip_info", new=AsyncMock(return_value={"journeys": {}})):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        result = await entry.start_reconfigure_flow(hass)
        assert result["type"] is FlowResultType.FORM
        with patch(
            "custom_components.db_info_plus.config_flow.DBInfoConfigFlow._test_connection", return_value=True
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_START: "zone.home", CONF_DESTINATION: "zone.gym"}
            )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_DESTINATION] == "zone.gym"
    assert entry.title == "Home -> Gym"
    assert entry.unique_id == "zone.home::zone.gym"
