"""Monitoring window follows delays, one check per trip at a time, fewer disk writes, push options."""
from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import async_mock_service

from homeassistant.core import HomeAssistant

from .test_extras import _pinned
from .test_planner import TZ, _journey


@pytest.mark.asyncio
async def test_window_follows_live_arrival(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    entry, planner, base, trip = await _pinned(hass, freezer)
    # planned arrival 12:03; the tram is 25 min late -> arrives 12:28
    planner._apply(trip, base, _journey(base), _journey(base, delay2=25), None)
    freezer.move_to(datetime(2026, 12, 9, 12, 20, tzinfo=TZ))   # after planned end + 15 min
    start, _, _ = planner.occurrence(trip)
    assert start == base                                       # still today's trip
    with patch("custom_components.db_info_plus.planner.get_trip_info",
               return_value={"journeys": {0: _journey(base, delay2=25)}}) as fetch:
        planner._last_check.clear()
        await planner._async_tick(None)
    assert fetch.call_count >= 1                               # still monitored


@pytest.mark.asyncio
async def test_no_overlapping_checks(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    entry, planner, base, trip = await _pinned(hass, freezer)
    gate = asyncio.Event()
    calls = 0

    async def slow(*args, **kwargs):
        nonlocal calls
        calls += 1
        await gate.wait()
        return {"journeys": {0: _journey(base)}}

    with patch("custom_components.db_info_plus.planner.get_trip_info", side_effect=slow):
        first = hass.async_create_task(planner._async_tick(None))
        await asyncio.sleep(0)
        planner._last_check.clear()                             # as if a minute passed
        await planner._async_tick(None)                         # must not start a 2nd check
        assert calls == 1
        gate.set()
        await first
    assert trip["id"] not in planner._checking


@pytest.mark.asyncio
async def test_saves_only_on_change(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    entry, planner, base, trip = await _pinned(hass, freezer)
    with patch.object(planner, "_save") as save:
        planner._apply(trip, base, _journey(base), _journey(base), None)    # first check -> save
        assert save.call_count == 1
        planner._apply(trip, base, _journey(base), _journey(base), None)    # nothing changed
        planner._apply(trip, base, _journey(base), _journey(base), None)
        assert save.call_count == 1
        planner._apply(trip, base, _journey(base), _journey(base, delay1=4), None)  # alert
        assert save.call_count == 2


@pytest.mark.asyncio
async def test_each_alert_is_its_own_notification(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    entry, planner, base, trip = await _pinned(hass, freezer)
    notify = async_mock_service(hass, "notify", "phone")
    planner._apply(trip, base, _journey(base), _journey(base, delay1=4), None)
    await hass.async_block_till_done()
    planner._apply(trip, base, _journey(base), _journey(base, delay1=6), None)
    await hass.async_block_till_done()
    assert len(notify) == 2
    for call in notify:
        data = call.data["data"]
        assert "tag" not in data
        assert data["channel"] == "DB Info Plus"
        assert data["priority"] == "high" and data["ttl"] == 0
        assert data["push"]["interruption-level"] == "time-sensitive"
