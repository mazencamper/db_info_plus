"""Tests for: vehicle position before boarding, last update, pin from a route."""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.db_info_plus.Journey import Journey
from custom_components.db_info_plus.Stop import Stop
from custom_components.db_info_plus.Train import Train, parse_train
from custom_components.db_info_plus.bahn_api import get_vehicle_run
from custom_components.db_info_plus.const import (
    CONF_CONNECTION_TYPE,
    CONF_DESTINATION,
    CONF_START,
    CONNECTION_ALL,
    DOMAIN,
)
from custom_components.db_info_plus.planner import approach

from .test_planner import TZ, _journey, _setup


def _fmt(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S%z") if t else None


def _run(base: datetime, live_until: int | None):
    """Bus run with 4 stops before 'Oberhausen Alstadener Str.' (your stop, index 4)."""
    names = ["Start A", "Halt B", "Halt C", "Halt D", "Oberhausen Alstadener Str.", "Duisburg Meiderich Bf"]
    out = []
    for i, name in enumerate(names):
        t = base + timedelta(minutes=2 * (i - 4))
        real = live_until is not None and i <= live_until
        out.append({
            "Name": name,
            "Arrival Time": _fmt(t) if i else None,
            "Arrival Time Real": _fmt(t + timedelta(minutes=1)) if real and i else None,
            "Departure Time": _fmt(t),
            "Departure Time Real": _fmt(t + timedelta(minutes=1)) if real else None,
        })
    return out


def _leg(base):
    return {
        "Name": "Bus 919",
        "Departure": "Oberhausen Alstadener Str.",
        "Departure Time": _fmt(base),
        "Stops": [{"Name": "Oberhausen Alstadener Str.", "Departure Time": _fmt(base)}],
    }


def test_approach_counts_stops_to_your_stop():
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    # live data up to "Halt C" (index 2, arrived 11:27), now 11:27:30
    pos = approach(_run(base, 2), _leg(base), base - timedelta(minutes=2, seconds=30))
    assert pos["stop"] == "Halt C" and pos["stops_away"] == 2 and pos["next"] == "Halt D"
    assert pos["line"] == "Bus 919" and not pos["at_your_stop"]


def test_approach_not_started_and_no_live_data():
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    pos = approach(_run(base, 0), _leg(base), base - timedelta(minutes=20))
    assert pos["not_started"] is True and pos["stop"] == "Start A" and pos["stops_away"] == 4
    assert approach(_run(base, None), _leg(base), base - timedelta(minutes=2)) is None


def test_approach_ends_when_the_bus_left_your_stop():
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    run = _run(base, 5)
    assert approach(run, _leg(base), base + timedelta(seconds=70))["at_your_stop"] is True
    assert approach(run, _leg(base), base + timedelta(minutes=3)) is None


def test_trip_id_from_db_navigator():
    train = parse_train({
        "verkehrsmittel": {"name": "Bus 919", "richtung": "X"},
        "zuglaufId": "2|#VN#1#ST#123#",
        "halte": [
            {"ort": {"name": "A"}, "abgangsDatum": "2026-12-09T11:20:00+01:00"},
            {"ort": {"name": "B"}, "ankunftsDatum": "2026-12-09T11:24:00+01:00"},
        ],
    })
    assert train.trip_id == "2|#VN#1#ST#123#"
    assert train.to_json(include_stops=True)["Trip Id"] == "2|#VN#1#ST#123#"
    assert "Trip Id" not in train.to_json()


@pytest.mark.asyncio
async def test_get_vehicle_run_parses_halte():
    response = MagicMock(status_code=200)
    response.json.return_value = {"halte": [
        {"ort": {"name": "Halt A"}, "abgangsDatum": "2026-12-09T11:20:00+01:00", "ezAbgangsDatum": "2026-12-09T11:21:00+01:00"},
        {"ort": {"name": "Halt B"}, "ankunftsDatum": "2026-12-09T11:24:00+01:00"},
    ]}
    session = MagicMock()
    session.get = AsyncMock(return_value=response)
    run = await get_vehicle_run(session, "2|#VN#1#")
    assert [s["Name"] for s in run] == ["Halt A", "Halt B"]
    assert run[0]["Departure Time Real"] is not None
    assert "zuglauf/2%7C%23VN%231%23" in session.get.call_args.args[0]

    session.get = AsyncMock(return_value=MagicMock(status_code=500, text="x"))
    assert await get_vehicle_run(session, "id") is None
    assert await get_vehicle_run(session, None) is None


@pytest.mark.asyncio
async def test_planner_shows_approach_before_boarding(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    freezer.move_to(datetime(2026, 12, 9, 9, 0, tzinfo=TZ))
    entry = await _setup(hass, options={})
    planner = entry.runtime_data
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base)}}):
        resp = await planner.async_search("Home", "Work", base, False)
    assert resp["query"]["searched"]
    await planner.async_pin(1)
    trip_id = next(iter(planner.trips))

    # journey of the check with a trip id on the first leg
    t1 = Train("Bus 919", "X", [
        Stop("Oberhausen Alstadener Str.", None, None, base, None, "1", []),
        Stop("Duisburg Meiderich Bf", base + timedelta(minutes=14), None, None, None, "3", []),
    ], [], trip_id="RUN1")
    t2 = Train("STR 903", "Y", [
        Stop("Duisburg Meiderich Bf", None, None, base + timedelta(minutes=21), None, "1", []),
        Stop("Duisburg Hamborn Rathaus", base + timedelta(minutes=33), None, None, None, "2", []),
    ], [])
    j = Journey([t1, t2]).to_json(include_stops=True)
    j["Source"] = "app.services-bahn.de"

    freezer.move_to(base - timedelta(minutes=2, seconds=30))
    run = AsyncMock(return_value=_run(base, 2))
    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: j}}), \
         patch("custom_components.db_info_plus.planner.get_vehicle_run", run):
        planner._last_check.clear()
        await planner._async_tick(None)
        await hass.async_block_till_done()
    assert run.call_args.args[1] == "RUN1"
    live = planner.live[trip_id]
    assert live["approach"]["stop"] == "Halt C" and live["approach"]["stops_away"] == 2
    assert live["status"] != "underway"  # waiting: leave alerts still work
    attrs = hass.states.get("sensor.fahrt_1").attributes
    assert attrs["approach"]["stop"] == "Halt C"
    assert attrs["checked"] is not None


@pytest.mark.asyncio
async def test_pin_from_route_sensor(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    freezer.move_to(datetime(2026, 12, 9, 9, 0, tzinfo=TZ))
    await _setup(hass, options={})
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    data = {"journeys": {0: _journey(base), 1: _journey(base + timedelta(minutes=20))}}
    route = MockConfigEntry(
        domain=DOMAIN, title="Home → Work",
        data={CONF_START: "zone.home", CONF_DESTINATION: "zone.work", CONF_CONNECTION_TYPE: CONNECTION_ALL},
        unique_id="zone.home::zone.work",
    )
    route.add_to_hass(hass)
    with patch("custom_components.db_info_plus.coordinator.get_trip_info", return_value=data):
        assert await hass.config_entries.async_setup(route.entry_id)
        await hass.async_block_till_done()

    from homeassistant.helpers import entity_registry as er
    reg = er.async_get(hass)
    ent1 = reg.async_get_entity_id("sensor", DOMAIN, f"{DOMAIN}_{route.entry_id}_1")
    ent2 = reg.async_get_entity_id("sensor", DOMAIN, f"{DOMAIN}_{route.entry_id}_2")
    s1 = hass.states.get(ent1)
    assert s1.attributes["last_update"] is not None and s1.attributes["pinned"] is False
    assert "last_update" not in hass.states.get(ent2).attributes

    resp = await hass.services.async_call(DOMAIN, "pin", {"entity_id": ent2, "lead": 7}, blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert resp["trip"]["time"] == "11:50" and resp["trip"]["lead"] == 7
    planner = next(e for e in hass.config_entries.async_entries(DOMAIN) if e.data.get("entry_type") == "planner").runtime_data
    trip = next(iter(planner.trips.values()))
    assert trip["start"] == [51.464, 6.838] and trip["dest"] == [51.494, 6.772]
    assert trip["start_label"] == "Home" and trip["dest_label"] == "Work"
    assert hass.states.get(ent2).attributes["pinned"] is True

    # again = remove that weekday
    await hass.services.async_call(DOMAIN, "pin", {"entity_id": ent2}, blocking=True)
    await hass.async_block_till_done()
    assert not planner.trips
    assert hass.states.get(ent2).attributes["pinned"] is False
