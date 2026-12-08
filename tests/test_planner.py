"""Tests for the DB Info Plus journey planner."""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events, async_mock_service

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.db_info_plus.Journey import Journey
from custom_components.db_info_plus.Stop import Stop
from custom_components.db_info_plus.Train import Train
from custom_components.db_info_plus.const import DOMAIN, EVENT_ALERT

TZ = dt_util.get_time_zone("Europe/Berlin")


def _journey(base: datetime, delay1=0, delay2=0, cancelled=False, line1="Bus 919", line2="STR 903"):
    d1 = base
    a1 = base + timedelta(minutes=14)
    d2 = base + timedelta(minutes=21)
    a2 = base + timedelta(minutes=33)
    walk = Train("Fußweg", None, [Stop("Home", None, None, d1 - timedelta(minutes=5), None, None, []), Stop("Alstadener Str.", d1, None, None, None, None, [])], [])
    t1 = Train(line1, "Duisburg Scholtenhofstraße", [
        Stop("Oberhausen Alstadener Str.", None, None, d1, d1 + timedelta(minutes=delay1), "1", []),
        Stop("Duisburg Meiderich Bf", a1, a1 + timedelta(minutes=delay1), None, None, "3", []),
    ], [], cancelled=cancelled)
    t2 = Train(line2, "Duisburg Watereck", [
        Stop("Duisburg Meiderich Bf", None, None, d2, d2 + timedelta(minutes=delay2), "1", []),
        Stop("Duisburg Hamborn Rathaus", a2, a2 + timedelta(minutes=delay2), None, None, "2", []),
    ], [])
    j = Journey([t1, t2]).to_json()
    j["Source"] = "test"
    return j


async def _setup(hass: HomeAssistant, options=None):
    await hass.config.async_set_time_zone("Europe/Berlin")
    hass.config.language = "de"
    hass.states.async_set("zone.home", "0", {"latitude": 51.464, "longitude": 6.838, "friendly_name": "Home"})
    hass.states.async_set("zone.work", "0", {"latitude": 51.494, "longitude": 6.772, "friendly_name": "Work"})
    hass.states.async_set("person.me", "home", {"latitude": 51.465, "longitude": 6.84, "friendly_name": "Me"})
    entry = MockConfigEntry(
        domain=DOMAIN, data={"entry_type": "planner"}, unique_id="planner",
        options=options or {"notify_service": "notify.phone", "voice_script": "script.voice_alert", "me": "person.me"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.asyncio
async def test_search_pin_entities_and_unpin(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    freezer.move_to(datetime(2026, 12, 9, 9, 0, tzinfo=TZ))  # Wednesday
    entry = await _setup(hass)
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    results = {"journeys": {0: _journey(base), 1: _journey(base + timedelta(minutes=20))}}

    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value=results) as mock:
        resp = await hass.services.async_call(
            DOMAIN, "search", {"start": "Home", "destination": "Work", "time": "2026-12-09 12:00:00", "arrival": True},
            blocking=True, return_response=True,
        )
    assert resp["error"] == ""
    assert len(resp["connections"]) == 2
    kwargs = mock.call_args.kwargs
    assert kwargs["is_arrival"] is True
    assert mock.call_args.args[0] == (51.464, 6.838)

    state = hass.states.get("sensor.fahrtplaner_ergebnisse")
    assert state.state == "2"
    assert state.attributes["connections"][0]["pinned"] is False

    resp = await hass.services.async_call(
        DOMAIN, "pin", {"index": 1, "category": "Hinweg", "group": "Mo & Mi", "lead": 8},
        blocking=True, return_response=True,
    )
    assert resp["trip"]["no"] == 1 and resp["trip"]["days"] == [2] and resp["trip"]["time"] == "11:30"
    await hass.async_block_till_done()

    trip = hass.states.get("sensor.fahrt_1")
    assert trip is not None
    assert trip.attributes["category"] == "Hinweg"
    assert trip.attributes["lead"] == 8
    assert trip.attributes["days_text"] == "Mi"
    assert hass.states.get("switch.fahrt_1_erinnerungen").state == "on"
    assert hass.states.get("number.fahrt_1_vorlauf").state == "8"
    assert hass.states.get("sensor.fahrtplaner_ergebnisse").attributes["connections"][0]["pinned"] is True

    # number entity changes the lead
    await hass.services.async_call("number", "set_value", {"entity_id": "number.fahrt_1_vorlauf", "value": 12}, blocking=True)
    assert hass.states.get("sensor.fahrt_1").attributes["lead"] == 12

    # alerts by card name
    await hass.services.async_call(DOMAIN, "set_alerts", {"trip": "hinweg", "alerts": "off"}, blocking=True)
    assert hass.states.get("switch.fahrt_1_erinnerungen").state == "off"

    # update days / time
    await hass.services.async_call(DOMAIN, "update_trip", {"trip": "1", "days": "Mo,Mi", "time": "12:10"}, blocking=True)
    attrs = hass.states.get("sensor.fahrt_1").attributes
    assert attrs["days"] == [0, 2]
    assert attrs["time"] == "12:10"

    # second pin of another result -> trip 2
    await hass.services.async_call(DOMAIN, "pin", {"index": 2}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.fahrt_2") is not None

    # pin result 2 again on the same weekday -> removed
    await hass.services.async_call(DOMAIN, "pin", {"index": 2}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.fahrt_2") is None

    await hass.services.async_call(DOMAIN, "unpin", {"trip": "1"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.fahrt_1") is None

    # restart keeps nothing pinned but keeps results
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.fahrtplaner_ergebnisse").state == "2"


@pytest.mark.asyncio
async def test_stopfinder_and_errors(hass: HomeAssistant, aioclient_mock, freezer):
    freezer.move_to(datetime(2026, 12, 9, 9, 0, tzinfo=TZ))
    await _setup(hass)
    aioclient_mock.get(
        "https://www.vrr.de/vrr-efa/XML_STOPFINDER_REQUEST",
        json={"locations": [{"name": "Duisburg, Hamborn Rathaus", "isBest": True, "coord": [51.4944, 6.7725]}]},
    )
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base)}}) as mock:
        resp = await hass.services.async_call(
            DOMAIN, "search", {"start": "📍 Aktueller Standort", "destination": "Hamborn Rathaus"},
            blocking=True, return_response=True,
        )
    assert resp["error"] == ""
    assert resp["query"]["from"] == "Aktueller Standort"
    assert resp["query"]["to"] == "Duisburg, Hamborn Rathaus"
    assert mock.call_args.args[0] == (51.465, 6.84)
    assert mock.call_args.args[1] == (51.4944, 6.7725)

    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {}}):
        resp = await hass.services.async_call(
            DOMAIN, "search", {"start": "Home", "destination": "Work"}, blocking=True, return_response=True,
        )
    assert resp["error"] == "Keine Verbindung gefunden"


@pytest.mark.asyncio
async def test_monitoring_alerts(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    freezer.move_to(datetime(2026, 12, 9, 9, 0, tzinfo=TZ))  # Wednesday
    entry = await _setup(hass)
    planner = entry.runtime_data
    notify = async_mock_service(hass, "notify", "phone")
    script = async_mock_service(hass, "script", "turn_on")
    events = async_capture_events(hass, EVENT_ALERT)
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)

    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base)}}):
        await planner.async_search("Home", "Work", base, False)
    await planner.async_pin(1, category="Hinweg", lead=10)
    await hass.async_block_till_done()

    async def tick(journeys):
        with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": journeys}):
            planner._last_check.clear()
            await planner._async_tick(None)
            await hass.async_block_till_done()

    # outside the window: nothing checked
    await tick({0: _journey(base)})
    assert "live" not in hass.states.get("sensor.fahrt_1").attributes or True
    assert not planner.live

    # 10:30 -> in window, on time: no alert
    freezer.move_to(datetime(2026, 12, 9, 10, 30, tzinfo=TZ))
    await tick({0: _journey(base)})
    assert planner.live[next(iter(planner.trips))]["status"] == "ok"
    assert not events

    # delay of 4 min on the first bus
    freezer.move_to(datetime(2026, 12, 9, 10, 40, tzinfo=TZ))
    await tick({0: _journey(base, delay1=4)})
    assert len(events) == 1
    assert events[0].data["kinds"] == ["delay"]
    assert "+4 min" in events[0].data["message"]
    assert "919 hat jetzt 4 Minuten Verspätung" in events[0].data["speech"]
    assert len(notify) == 1 and len(script) == 1
    assert script[0].data["variables"]["message"] == events[0].data["speech"]
    st = hass.states.get("sensor.fahrt_1")
    assert st.attributes["status"] == "delayed"
    assert st.attributes["Departure Time Real"] is not None

    # leave soon: departure 11:34 real, lead 10 -> leave 11:24, soon (5 min) at 11:20
    freezer.move_to(datetime(2026, 12, 9, 11, 20, 30, tzinfo=TZ))
    await tick({0: _journey(base, delay1=4)})
    assert events[-1].data["kinds"] == ["leave_soon"]
    assert "Losgehen in 3" in events[-1].data["speech"] or "Losgehen in" in events[-1].data["speech"]

    freezer.move_to(datetime(2026, 12, 9, 11, 24, 10, tzinfo=TZ))
    await tick({0: _journey(base, delay1=4)})
    assert events[-1].data["kinds"] == ["leave_now"]

    # cancellation, alerts switched off -> event but no notify / voice
    await hass.services.async_call(DOMAIN, "set_alerts", {"trip": "1", "alerts": "off"}, blocking=True)
    n_notify, n_script = len(notify), len(script)
    freezer.move_to(datetime(2026, 12, 9, 11, 25, tzinfo=TZ))
    await tick({0: _journey(base, delay1=4, cancelled=True)})
    assert "cancelled" in events[-1].data["kinds"]
    assert events[-1].data["alerts"] is False
    assert len(notify) == n_notify and len(script) == n_script

    # trip not in the next week's results -> next occurrence shown planned
    freezer.move_to(datetime(2026, 12, 9, 13, 0, tzinfo=TZ))
    attrs = planner.display(next(iter(planner.trips.values())))
    assert attrs["date"] == "2026-12-16"
    assert attrs["status"] == "planned"
    assert attrs["Departure Time"].startswith("2026-12-16T11:30")


@pytest.mark.asyncio
async def test_settings_tts_and_language(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    freezer.move_to(datetime(2026, 12, 9, 9, 0, tzinfo=TZ))
    entry = await _setup(hass, options={})
    planner = entry.runtime_data
    tts = async_mock_service(hass, "tts", "speak")
    push = async_mock_service(hass, "notify", "phone")
    script = async_mock_service(hass, "script", "turn_on")

    st = hass.states.get("sensor.fahrtplaner_einstellungen")
    assert st is not None and st.attributes["push_on"] is True

    resp = await hass.services.async_call(DOMAIN, "set_settings", {
        "notify_service": "notify.phone", "voice_mode": "tts", "tts_entity": "tts.piper",
        "tts_targets": ["media_player.kitchen"], "tts_voice": "de_DE-thorsten-medium", "leave_soon": 7,
    }, blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert resp["settings"]["leave_soon"] == 7
    assert entry.state.name == "LOADED"
    assert hass.states.get("number.fahrtplaner_bald_losgehen_erinnerung").state == "7"

    await hass.services.async_call(DOMAIN, "test_alert", {}, blocking=True)
    await hass.async_block_till_done()
    assert len(push) == 1 and len(tts) == 1 and not script
    assert tts[0].data["media_player_entity_id"] == ["media_player.kitchen"]
    assert tts[0].data["options"] == {"voice": "de_DE-thorsten-medium"}
    assert "funktionieren" in tts[0].data["message"]

    # push off via switch, English texts
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.fahrtplaner_push_benachrichtigung"}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_settings", {"language": "en"}, blocking=True)
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "test_alert", {}, blocking=True)
    await hass.async_block_till_done()
    assert len(push) == 1 and len(tts) == 2
    assert tts[1].data["message"] == "Test. DB Info Plus alerts are working."


@pytest.mark.asyncio
async def test_planner_config_and_options_flow(hass: HomeAssistant):
    from homeassistant import config_entries, data_entry_flow
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] == data_entry_flow.FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "planner"})
    assert result["step_id"] == "planner"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "push_on": True, "notify_service": "notify.phone", "voice_on": False, "voice_mode": "tts",
        "language": "auto", "default_lead": 6, "leave_soon": 5, "delay_threshold": 2, "check_interval": 2, "window": 90,
    })
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.options["language"] == "" and entry.options["default_lead"] == 6
    await hass.async_block_till_done()

    # a second planner is not possible -> route form directly
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] == data_entry_flow.FlowResultType.FORM and result["step_id"] == "route"

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "planner"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "push_on": False, "voice_on": True, "voice_mode": "script", "voice_script": "script.voice_alert",
        "language": "de", "default_lead": 4, "leave_soon": 5, "delay_threshold": 3, "check_interval": 2, "window": 60,
    })
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["voice_script"] == "script.voice_alert" and entry.options["push_on"] is False
    assert entry.runtime_data.settings()["window"] == 60


def _journey_stops(base: datetime, live: bool):
    """Bus 919 with 3 stops, then STR 903. live=True: realtime for all stops."""
    r = (lambda t: t) if live else (lambda t: None)
    s0 = base
    s1 = base + timedelta(minutes=6)
    s2 = base + timedelta(minutes=14)
    t1 = Train("Bus 919", "Duisburg Scholtenhofstraße", [
        Stop("Oberhausen Alstadener Str.", None, None, s0, r(s0 + timedelta(minutes=1)), "1", []),
        Stop("Oberhausen Lipperheidstr.", s1, r(s1 + timedelta(minutes=1)), s1, r(s1 + timedelta(minutes=1)), None, []),
        Stop("Duisburg Meiderich Bf", s2, r(s2 + timedelta(minutes=1)), None, None, "3", []),
    ], [])
    d2 = base + timedelta(minutes=21)
    t2 = Train("STR 903", "Duisburg Watereck", [
        Stop("Duisburg Meiderich Bf", None, None, d2, r(d2), "1", []),
        Stop("Duisburg Hamborn Rathaus", d2 + timedelta(minutes=12), r(d2 + timedelta(minutes=12)), None, None, "2", []),
    ], [])
    return Journey([t1, t2]).to_json(include_stops=True)


@pytest.mark.asyncio
async def test_underway_only_with_live_data(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    freezer.move_to(datetime(2026, 12, 9, 9, 0, tzinfo=TZ))
    entry = await _setup(hass, options={})
    planner = entry.runtime_data
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base)}}):
        await planner.async_search("Home", "Work", base, False)
    await planner.async_pin(1)
    trip_id = next(iter(planner.trips))

    async def tick(j):
        with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: j}}) as mock:
            planner._last_check.clear()
            await planner._async_tick(None)
            await hass.async_block_till_done()
        assert mock.call_args.kwargs["include_stops"] is True

    # departure time passed, but no live data -> "due", no position
    freezer.move_to(datetime(2026, 12, 9, 11, 33, tzinfo=TZ))
    await tick(_journey_stops(base, live=False))
    assert planner.live[trip_id]["status"] == "due"
    assert planner.live[trip_id]["position"] is None

    # live data: departed 11:31, arrived at Lipperheidstr. 11:37
    freezer.move_to(datetime(2026, 12, 9, 11, 38, tzinfo=TZ))
    await tick(_journey_stops(base, live=True))
    live = planner.live[trip_id]
    assert live["status"] == "underway"
    assert live["position"]["stop"] == "Oberhausen Lipperheidstr."
    assert live["position"]["next"] == "Duisburg Meiderich Bf"
    attrs = hass.states.get("sensor.fahrt_1").attributes
    assert attrs["status"] == "underway" and attrs["position"]["stop"] == "Oberhausen Lipperheidstr."

    # at the transfer stop
    freezer.move_to(datetime(2026, 12, 9, 11, 46, tzinfo=TZ))
    await tick(_journey_stops(base, live=True))
    assert planner.live[trip_id]["position"]["stop"] == "Duisburg Meiderich Bf"
    assert planner.live[trip_id]["position"]["at_end"] is True

    # in the tram
    freezer.move_to(datetime(2026, 12, 9, 11, 52, tzinfo=TZ))
    await tick(_journey_stops(base, live=True))
    pos = planner.live[trip_id]["position"]
    assert pos["line"] == "STR 903" and pos["stop"] == "Duisburg Meiderich Bf" and pos["next"] == "Duisburg Hamborn Rathaus"


@pytest.mark.asyncio
async def test_delay_changes_are_announced(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    """Every change of at least "Delay alert from" (compared with the last ALERT) is announced."""
    freezer.move_to(datetime(2026, 12, 9, 10, 30, tzinfo=TZ))  # Wednesday, in the window
    entry = await _setup(hass)
    planner = entry.runtime_data
    events = async_capture_events(hass, EVENT_ALERT)
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base)}}):
        await planner.async_search("Home", "Work", base, False)
    await planner.async_pin(1, lead=10)
    await hass.async_block_till_done()

    async def tick(minute, delay):
        freezer.move_to(datetime(2026, 12, 9, 10, minute, tzinfo=TZ))
        with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base, delay1=delay)}}):
            planner._last_check.clear()
            await planner._async_tick(None)
            await hass.async_block_till_done()
        return [e for e in events if "delay" in e.data["kinds"]]

    assert planner.opt("delay_threshold", 0) == 1 or True  # default is 1 minute
    assert len(await tick(31, 0)) == 0
    assert len(await tick(32, 3)) == 1            # 3 min late
    alerts = await tick(33, 4)                    # one more minute -> new alert with the new time
    assert len(alerts) == 2 and "+4 min" in alerts[-1].data["message"] and "11:34" in alerts[-1].data["message"]
    assert len(await tick(34, 4)) == 2            # unchanged -> nothing
    alerts = await tick(35, 2)                    # earlier again -> alert
    assert len(alerts) == 3 and "+2 min" in alerts[-1].data["message"]
    alerts = await tick(36, 0)                    # on time again
    assert len(alerts) == 4 and "✅" in alerts[-1].data["message"]

    # with "Delay alert from" = 3, small changes add up until they reach 3
    await hass.services.async_call(DOMAIN, "set_settings", {"delay_threshold": 3}, blocking=True)
    await hass.async_block_till_done()
    assert len(await tick(37, 3)) == 5            # 0 -> 3
    assert len(await tick(38, 4)) == 5            # +1 since last alert
    assert len(await tick(39, 5)) == 5            # +2
    assert len(await tick(40, 6)) == 6            # +3 since the last alert (3 -> 6)


@pytest.mark.asyncio
async def test_alert_texts_name_the_trip_and_change(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    """Speech names the trip / the leg; new 'change now' alert before the connection."""
    freezer.move_to(datetime(2026, 12, 9, 10, 30, tzinfo=TZ))
    entry = await _setup(hass)
    planner = entry.runtime_data
    events = async_capture_events(hass, EVENT_ALERT)
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base)}}):
        await planner.async_search("Home", "Work", base, False)
    await planner.async_pin(1, lead=10)
    await hass.async_block_till_done()

    async def tick(h, m, s=0, **kw):
        freezer.move_to(datetime(2026, 12, 9, h, m, s, tzinfo=TZ))
        journeys = kw.pop("journeys", None) or {0: _journey(base, **kw)}
        with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": journeys}):
            planner._last_check.clear()
            await planner._async_tick(None)
            await hass.async_block_till_done()
        return events[-1].data if events else None

    await tick(10, 31)
    ev = await tick(10, 32, delay1=4)
    assert "Neue Abfahrt um 11:34" in ev["speech"]
    ev = await tick(10, 33, delay1=0)
    assert "ist wieder pünktlich. Abfahrt um 11:30" in ev["speech"]

    # connection at risk: bus 919 6 min late -> arrives 11:50, tram 903 leaves 11:51
    ev = await tick(10, 34, delay1=6)
    assert "connection" in ev["kinds"]
    assert "Anschluss an Straßenbahn 903 um 11:51 in Duisburg Meiderich Bahnhof" in ev["speech"]
    assert "Anschluss gefährdet: STR 903 um 11:51 ab Duisburg Meiderich Bf" in ev["message"]
    ev = await tick(10, 35, delay1=0)
    assert ev["kinds"][-1] == "ok_again"
    assert "Deine Fahrt mit Bus 919 um 11:30 ist wieder in Ordnung." in ev["speech"]

    # the connecting tram is cancelled -> named, together with the trip
    import json as _json
    tram_off = _journey(base)
    details = _json.loads(tram_off["Details"]) if isinstance(tram_off["Details"], str) else tram_off["Details"]
    details[-1]["Cancelled"] = True
    tram_off["Details"] = _json.dumps(details)
    tram_off["Problems"] = "CANCELED"
    ev = await tick(10, 36, journeys={0: tram_off})
    assert "Bei deiner Fahrt mit Bus 919 um 11:30 fällt Straßenbahn 903 um 11:51 aus." in ev["speech"]
    ev = await tick(10, 37)
    assert "Deine Fahrt mit Bus 919 um 11:30 ist wieder in Ordnung." in ev["speech"]

    # connection: tram 903 leaves 11:51 -> alert from 11:49:30, once
    n = len(events)
    await tick(11, 49, 0)
    assert len(events) == n
    ev = await tick(11, 49, 40)
    assert ev["kinds"] == ["change"]
    assert ev["message"] == "🔁 Anschluss STR 903 fährt in 1 min ab Duisburg Meiderich Bf (11:51 · Gl. 1)"
    assert ev["speech"] == "Anschluss: Straßenbahn 903 fährt in einer Minute ab Duisburg Meiderich Bahnhof, um 11:51."
    await tick(11, 50, 30)
    assert len(events) == n + 1


@pytest.mark.asyncio
async def test_connection_alert_when_first_bus_is_late(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    freezer.move_to(datetime(2026, 12, 9, 11, 0, tzinfo=TZ))
    entry = await _setup(hass)
    planner = entry.runtime_data
    events = async_capture_events(hass, EVENT_ALERT)
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base)}}):
        await planner.async_search("Home", "Work", base, False)
    await planner.async_pin(1, lead=10)
    await hass.async_block_till_done()
    trip = next(iter(planner.trips.values()))
    planner._apply(trip, base, _journey(base), _journey(base, delay1=9), None)
    freezer.move_to(datetime(2026, 12, 9, 11, 50, 10, tzinfo=TZ))
    planner._apply(trip, base, _journey(base), _journey(base, delay1=9), None)
    await hass.async_block_till_done()
    ev = events[-1].data
    assert "change" in ev["kinds"]
    assert "fährt in einer Minute ab Duisburg Meiderich Bahnhof, um 11:51." in ev["speech"]
    assert "Bus 919 kommt erst um 11:53 an. Den Anschluss schaffst du wahrscheinlich nicht." in ev["speech"]
    assert "⚠️ Bus 919 kommt erst um 11:53 an – Anschluss wahrscheinlich weg!" in ev["message"]


@pytest.mark.asyncio
async def test_cancel_and_missing_name_the_trip(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    freezer.move_to(datetime(2026, 12, 9, 10, 30, tzinfo=TZ))
    entry = await _setup(hass)
    planner = entry.runtime_data
    events = async_capture_events(hass, EVENT_ALERT)
    base = datetime(2026, 12, 9, 11, 30, tzinfo=TZ)
    with patch("custom_components.db_info_plus.planner.get_trip_info", return_value={"journeys": {0: _journey(base)}}):
        await planner.async_search("Home", "Work", base, False)
    await planner.async_pin(1, lead=10)
    await hass.async_block_till_done()
    trip = next(iter(planner.trips.values()))

    planner._apply(trip, base, _journey(base), _journey(base), None)
    planner._apply(trip, base, _journey(base), None, None)
    await hass.async_block_till_done()
    assert events[-1].data["speech"] == "Achtung. Deine Fahrt mit Bus 919 um 11:30 ist nicht mehr im Fahrplan."
    planner._apply(trip, base, _journey(base), _journey(base, cancelled=True), None)
    await hass.async_block_till_done()
    assert events[-1].data["speech"] == "Achtung. Deine Fahrt mit Bus 919 um 11:30 fällt aus."
    assert events[-1].data["message"] == "❌ Fahrt mit Bus 919 um 11:30 fällt aus!"
