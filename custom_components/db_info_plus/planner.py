"""Journey planner of DB Info Plus.

Free search (any start / destination / time), pinning of single trips with
a weekly repetition, and live monitoring of the pinned trips with alerts.

The trip search itself is the one of DB Info (bahn_api.get_trip_info: DB
Navigator first, EFA + transitous.org as fallback), so results look exactly
like the connections of a normal DB Info route.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
import json
import logging
import re
import uuid

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .bahn_api import TripSourcesUnavailable, get_trip_info, get_vehicle_run
from .control import fetching_active, get_control
from .const import (
    API_TIME_ZONE,
    CONF_CHECK_INTERVAL,
    CONF_DEFAULT_LEAD,
    CONF_DELAY_THRESHOLD,
    CONF_LEAVE_SOON,
    CONF_ME,
    CONF_NOTIFY,
    CONF_VOICE,
    CONF_WINDOW,
    CONF_LANGUAGE,
    CONF_PUSH_ON,
    CONF_VOICE_ON,
    CONF_VOICE_MODE,
    CONF_TTS_ENTITY,
    CONF_TTS_TARGETS,
    CONF_TTS_VOICE,
    SETTINGS_DEFAULTS,
    CURRENT_LOCATION,
    DEFAULT_CHECK_INTERVAL,
    DEFAULT_DEFAULT_LEAD,
    DEFAULT_DELAY_THRESHOLD,
    DEFAULT_LEAVE_SOON,
    DEFAULT_WINDOW,
    DOMAIN,
    EVENT_ALERT,
    SIGNAL_PLANNER,
    SIGNAL_TRIP_ADDED,
    SIGNAL_TRIP_REMOVED,
    SIGNAL_CONTROL,
    SIGNAL_TRIP_UPDATED,
)
from .sessions import async_get_dbnav_session
from .texts import kind_key, speak_stop, texts

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1
NO_DATA_AFTER = 3      # failed checks in a row before "no live data"
ARRIVAL_CHANGE = 2     # minutes the arrival must move for an alert
APPROACH_BEFORE = 20   # follow the first vehicle from this many minutes before leaving home
# monitoring fields whose change is worth writing to disk
PERSIST_KEYS = ("status", "found", "announced", "changes", "ann_arr", "soon", "now", "nodata")
WALK = "Fußweg"
DAY_NAMES = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]

STOPFINDER_URLS = [
    "https://www.vrr.de/vrr-efa/XML_STOPFINDER_REQUEST",
    "https://www.efa.de/hit-efa/XML_STOPFINDER_REQUEST",
]
_STOPFINDER_TIMEOUT = aiohttp.ClientTimeout(total=10)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def parse_time(value) -> datetime | None:
    """Parse a time string of the journey JSON ("2026-08-19T19:59:00+0200")."""
    if not value:
        return None
    try:
        text = str(value)
        if re.search(r"[+-]\d{4}$", text):
            text = text[:-2] + ":" + text[-2:]
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=API_TIME_ZONE)
        return parsed
    except (TypeError, ValueError):
        return None


def format_time(value: datetime | None) -> str | None:
    if value is None:
        return None
    return dt_util.as_local(value).strftime("%Y-%m-%dT%H:%M:%S%z")


def details_of(journey: dict) -> list[dict]:
    raw = journey.get("Details") or "[]"
    if isinstance(raw, list):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return []


def trains_of(journey: dict) -> list[dict]:
    return [t for t in details_of(journey) if t.get("Name") != WALK]


def line_token(name: str) -> str:
    """'Bus 919' -> '919', 'STR 903' -> '903', 'RE 5 (32884)' -> 'RE5', 'S 3' -> 'S3'."""
    text = re.sub(r"\s*\(\d+\)\s*$", "", str(name or "")).strip()
    tokens = text.split()
    if not tokens:
        return ""
    last = tokens[-1].upper()
    if last.isdigit() and len(tokens) >= 2 and tokens[-2].upper() in _PREFIXES:
        return tokens[-2].upper() + last
    return last


_PREFIXES = {"RE", "RB", "S", "U", "IC", "ICE", "EC", "IRE", "MEX", "SB", "NE", "CE", "ERB", "ECE", "RJ", "RJX", "FLX", "NJ", "EN"}


def signature(journey: dict) -> list[str]:
    return [line_token(t.get("Name")) for t in trains_of(journey)]


def first_departure(journey: dict) -> datetime | None:
    trains = trains_of(journey)
    if trains:
        return parse_time(trains[0].get("Departure Time"))
    return parse_time(journey.get("Departure Time"))


def first_departure_real(journey: dict) -> datetime | None:
    trains = trains_of(journey)
    if trains:
        return parse_time(trains[0].get("Departure Time Real")) or parse_time(trains[0].get("Departure Time"))
    return parse_time(journey.get("Departure Time Real")) or parse_time(journey.get("Departure Time"))


def shift_wallclock(value: datetime | None, days: int, minutes: int = 0) -> datetime | None:
    """Move a time by whole days (keeping the wall-clock time across DST) and minutes."""
    if value is None:
        return None
    local = value.astimezone(API_TIME_ZONE).replace(tzinfo=None)
    local = local + timedelta(days=days, minutes=minutes)
    return local.replace(tzinfo=API_TIME_ZONE)


_TIME_KEYS = ("Departure Time", "Arrival Time")


def shift_journey(journey: dict, days: int, minutes: int = 0) -> dict:
    """Planned copy of a journey moved to another day; realtime values removed."""
    out = deepcopy(journey)
    for key in _TIME_KEYS:
        out[key] = format_time(shift_wallclock(parse_time(out.get(key)), days, minutes))
        out[key + " Real"] = None
    details = details_of(out)
    for train in details:
        if train.get("Name") == WALK:
            continue
        for key in _TIME_KEYS:
            train[key] = format_time(shift_wallclock(parse_time(train.get(key)), days, minutes))
            train[key + " Real"] = None
        train["Notes"] = []
    out["Details"] = json.dumps(details, ensure_ascii=False)
    out["Problems"] = None
    return out


def delay_minutes(planned, real) -> int:
    p, r = parse_time(planned), parse_time(real)
    if p is None or r is None:
        return 0
    return round((r - p).total_seconds() / 60)


def _rt(stop: dict, key: str):
    """Realtime value of a stop time, only if the source sent one."""
    return parse_time(stop.get(f"{key} Time Real"))


def locate(trains: list[dict], now: datetime) -> dict | None:
    """Where the vehicle is right now, from live data only.

    Returns None while the departure from the first stop is not confirmed:
    the first stop needs a live departure time in the past, and a later stop
    of the same vehicle must carry live data too (the vehicle reports).
    """
    if not trains:
        return None
    first = trains[0].get("Stops") or []
    if len(first) < 2:
        return None
    dep = _rt(first[0], "Departure")
    if dep is None or dep > now - timedelta(seconds=30):
        return None
    if not any(_rt(s, "Arrival") or _rt(s, "Departure") for s in first[1:]):
        return None
    result = None
    for train in trains:
        stops = train.get("Stops") or []
        if not stops:
            continue
        start = _rt(stops[0], "Departure") or parse_time(stops[0].get("Departure Time"))
        if start is None or start > now:
            break
        for i, stop in enumerate(stops):
            arr = _rt(stop, "Arrival") or (_rt(stop, "Departure") if i else None)
            if i == 0 or (arr is not None and arr <= now):
                nxt = stops[i + 1] if i + 1 < len(stops) else None
                result = {
                    "line": train.get("Name"),
                    "stop": stop.get("Name"),
                    "next": nxt.get("Name") if nxt else None,
                    "next_time": format_time(_rt(nxt, "Arrival") or parse_time(nxt.get("Arrival Time"))) if nxt else None,
                    "at_end": nxt is None,
                    "time": format_time(arr if i else _rt(stop, "Departure")),
                }
    return result


def approach(run: list[dict], train: dict, now: datetime) -> dict | None:
    """Where the vehicle you are going to take is now, before you get on.

    run is the whole vehicle run (all its stops, see get_vehicle_run), train
    is the first leg of the trip. Uses live times only: returns None when the
    run has no live data or the vehicle has already left your stop.
    """
    stops = (train.get("Stops") or [])
    board = stops[0] if stops else {"Name": train.get("Departure"), "Departure Time": train.get("Departure Time")}
    name = board.get("Name")
    planned = parse_time(board.get("Departure Time"))
    idx = None
    for i, stop in enumerate(run):
        if stop.get("Name") != name:
            continue
        if idx is None:
            idx = i
        if planned and parse_time(stop.get("Departure Time")) == planned:
            idx = i
            break
    if idx is None:
        return None
    before = run[: idx + 1]
    if not any(_rt(s, "Arrival") or _rt(s, "Departure") for s in before):
        return None  # no live data for this vehicle
    left = _rt(run[idx], "Departure")
    if left and left <= now - timedelta(seconds=30):
        return None  # already left your stop
    cur = None
    for i, stop in enumerate(before):
        seen = _rt(stop, "Arrival") or (_rt(stop, "Departure") if i == 0 else None)
        if seen is not None and seen <= now:
            cur = i
    line = train.get("Name")
    if cur is None:
        first_dep = _rt(run[0], "Departure") or parse_time(run[0].get("Departure Time"))
        return {
            "line": line,
            "stop": run[0].get("Name"),
            "stops_away": idx,
            "not_started": True,
            "time": format_time(first_dep),
        }
    nxt = run[cur + 1] if cur < idx else None
    return {
        "line": line,
        "stop": before[cur].get("Name"),
        "stops_away": idx - cur,
        "at_your_stop": cur == idx,
        "next": nxt.get("Name") if nxt else None,
        "next_time": format_time(_rt(nxt, "Arrival") or parse_time(nxt.get("Arrival Time"))) if nxt else None,
        "time": format_time(_rt(before[cur], "Arrival") or _rt(before[cur], "Departure")),
    }


def hm(value: datetime | None) -> str:
    return value.astimezone(API_TIME_ZONE).strftime("%H:%M") if value else "–"


def push_data(tag: str | None) -> dict:
    """Companion app options: delivered at once, own Android channel
    (sound / Do-not-disturb can be set for it on the phone), time-sensitive
    on iOS. Without a tag every alert stays as its own notification."""
    data = {
        "priority": "high",
        "ttl": 0,
        "channel": "DB Info Plus",
        "importance": "high",
        "notification_icon": "mdi:bus-clock",
        "push": {"interruption-level": "time-sensitive"},
    }
    if tag:
        data["tag"] = tag
    return data


def leg_ref(train: dict, tx: dict, spoken: bool, when: datetime | None) -> str:
    """Push: 'STR 903 um 11:51'. Spoken: 'Straßenbahn 903 um 11:51'."""
    name = str(train.get("Name") or "")
    label = f"{tx['kind'][kind_key(name)]} {line_token(name)}" if spoken else name
    return f"{label} {tx['at']} {hm(when)}" if when else label


def risky_connection(trains: list[dict]) -> dict | None:
    """The connection with the least time to change (the one at risk)."""
    best, best_slack = None, None
    for i in range(1, len(trains)):
        arrive = parse_time(trains[i - 1].get("Arrival Time Real")) or parse_time(trains[i - 1].get("Arrival Time"))
        leave = parse_time(trains[i].get("Departure Time Real")) or parse_time(trains[i].get("Departure Time"))
        if arrive is None or leave is None:
            continue
        slack = (leave - arrive).total_seconds()
        if best_slack is None or slack < best_slack:
            best, best_slack = trains[i], slack
    return best if best is not None else (trains[1] if len(trains) > 1 else None)


# --------------------------------------------------------------------------
# planner
# --------------------------------------------------------------------------
class Planner:
    """Search, pinned trips and their monitoring for one planner entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._store = Store(hass, STORE_VERSION, f"{DOMAIN}.planner_{entry.entry_id}")
        self.trips: dict[str, dict] = {}
        self.next_no = 1
        self.inputs = {"from": "", "to": "", "time": None, "arrival": False}
        self.results: list[dict] = []
        self.query: dict = {}
        self.error = ""
        self.searching = False
        self.live: dict[str, dict] = {}
        self._last_check: dict[str, datetime] = {}
        self._checking: set[str] = set()
        self._motis: dict[str, dict] = {}
        self._unsub = None
        self._lock = asyncio.Lock()

    # ---- options ----------------------------------------------------------
    def opt(self, key, default):
        return self.entry.options.get(key, self.entry.data.get(key, default))

    # ---- storage ----------------------------------------------------------
    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.trips = {t["id"]: t for t in data.get("trips", [])}
        self.next_no = data.get("next_no", max([t.get("no", 0) for t in self.trips.values()] + [0]) + 1)
        inputs = data.get("inputs") or {}
        self.inputs.update({k: inputs[k] for k in ("from", "to", "arrival") if k in inputs})
        if inputs.get("time"):
            self.inputs["time"] = dt_util.parse_datetime(inputs["time"])
        res = data.get("results") or {}
        self.results = res.get("connections", [])
        self.query = res.get("query", {})
        self.error = res.get("error", "")
        # monitoring state (what was already announced), so a restart during a
        # trip does not repeat alerts; old occurrences are dropped
        limit = dt_util.now() - timedelta(hours=12)
        for trip_id, live in (data.get("live") or {}).items():
            start = dt_util.parse_datetime(str(live.get("start") or ""))
            if trip_id in self.trips and start and start > limit:
                self.live[trip_id] = live

    async def async_flush(self) -> None:
        await self._store.async_save(self._data())

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(self._data, 2)

    def _data(self) -> dict:
        return {
            "trips": list(self.trips.values()),
            "next_no": self.next_no,
            "inputs": {
                "from": self.inputs["from"],
                "to": self.inputs["to"],
                "arrival": self.inputs["arrival"],
                "time": self.inputs["time"].isoformat() if isinstance(self.inputs["time"], datetime) else self.inputs["time"],
            },
            "results": {"connections": self.results, "query": self.query, "error": self.error},
            "live": self.live,
        }

    # ---- lifecycle --------------------------------------------------------
    @callback
    def async_start(self) -> None:
        self._unsub = async_track_time_interval(self.hass, self._async_tick, timedelta(seconds=60))
        self._unsub_control = async_dispatcher_connect(self.hass, SIGNAL_CONTROL, self._control_changed)
        self.hass.async_create_task(self._async_tick(None))

    @callback
    def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        if getattr(self, "_unsub_control", None):
            self._unsub_control()
            self._unsub_control = None

    @property
    def paused(self) -> bool:
        """Master switch "Data fetching" is off: no monitoring, no alerts."""
        return not fetching_active(self.hass)

    @callback
    def _control_changed(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_PLANNER)
        for trip_id in list(self.trips):
            async_dispatcher_send(self.hass, SIGNAL_TRIP_UPDATED, trip_id)
        if not self.paused:
            # resumed: check right away instead of waiting for the next minute
            self._last_check.clear()
            self.hass.async_create_task(self._async_tick(None))

    # ---- inputs -----------------------------------------------------------
    @callback
    def set_input(self, key: str, value) -> None:
        self.inputs[key] = value
        self._save()
        async_dispatcher_send(self.hass, SIGNAL_PLANNER)

    # ---- places -----------------------------------------------------------
    def place_choices(self) -> list[str]:
        out = [CURRENT_LOCATION]
        for domain in ("zone", "person"):
            for state in sorted(self.hass.states.async_all(domain), key=lambda s: s.name):
                if "latitude" in state.attributes and "longitude" in state.attributes:
                    out.append(state.name)
        return out

    def _entity_coords(self, entity_id: str):
        state = self.hass.states.get(entity_id)
        if state and "latitude" in state.attributes and "longitude" in state.attributes:
            return (float(state.attributes["latitude"]), float(state.attributes["longitude"]), state.name)
        return None

    async def async_resolve(self, text: str):
        """Text -> (lat, lon, label). Raises ValueError with a readable message."""
        text = str(text or "").strip()
        if not text:
            raise ValueError("leer")
        if text == CURRENT_LOCATION or text.lower() in ("current location", "standort", "gps", "hier", "here"):
            me = self.opt(CONF_ME, "")
            candidates = [me] if me else [s.entity_id for s in self.hass.states.async_all("person")]
            for entity_id in candidates:
                coords = self._entity_coords(entity_id)
                if coords:
                    return (coords[0], coords[1], "Aktueller Standort")
            raise ValueError("keine GPS-Position")
        if re.match(r"^(zone|person|device_tracker)\.", text):
            coords = self._entity_coords(text)
            if coords:
                return coords
        for domain in ("zone", "person"):
            for state in self.hass.states.async_all(domain):
                if state.name.lower() == text.lower():
                    coords = self._entity_coords(state.entity_id)
                    if coords:
                        return coords
        match = re.match(r"^\s*(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)\s*$", text)
        if match:
            return (float(match.group(1)), float(match.group(2)), text)
        return await self._stopfinder(text)

    async def _stopfinder(self, text: str):
        session = async_get_clientsession(self.hass)
        params = {
            "outputFormat": "rapidJSON",
            "type_sf": "any",
            "name_sf": text,
            "anyObjFilter_sf": "0",
            "coordOutputFormat": "WGS84[dd.ddddd]",
            "serverInfo": "0",
        }
        for url in STOPFINDER_URLS:
            try:
                async with session.get(url, params=params, timeout=_STOPFINDER_TIMEOUT) as resp:
                    resp.raise_for_status()
                    data = await resp.json(content_type=None)
            except Exception as err:  # pylint: disable=broad-except
                _LOGGER.debug("Stopfinder %s failed: %s", url, err)
                continue
            locations = data.get("locations") or []
            locations = sorted(locations, key=lambda l: (not l.get("isBest"), -(l.get("matchQuality") or 0)))
            for loc in locations:
                coord = loc.get("coord")
                if isinstance(coord, list) and len(coord) == 2:
                    lat, lon = float(coord[0]), float(coord[1])
                    if abs(lat) > 90:  # not WGS84 -> skip
                        continue
                    return (lat, lon, loc.get("name") or text)
        raise ValueError(f"nicht gefunden: {text}")

    # ---- search -----------------------------------------------------------
    async def async_search(self, start=None, destination=None, when=None, arrival=None) -> dict:
        start = start if start is not None else self.inputs["from"]
        destination = destination if destination is not None else self.inputs["to"]
        arrival = bool(self.inputs["arrival"] if arrival is None else arrival)
        when = when or self.inputs["time"] or dt_util.now()
        if isinstance(when, str):
            when = dt_util.parse_datetime(when) or dt_util.now()
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt_util.get_default_time_zone())

        self.searching = True
        async_dispatcher_send(self.hass, SIGNAL_PLANNER)
        error = ""
        connections: list[dict] = []
        query = {"from": start, "to": destination, "time": when.isoformat(), "arrival": arrival}
        searched = dt_util.now().isoformat()
        try:
            try:
                s = await self.async_resolve(start)
            except ValueError as err:
                raise ValueError(f"Start {err}") from err
            try:
                d = await self.async_resolve(destination)
            except ValueError as err:
                raise ValueError(f"Ziel {err}") from err
            query.update({"from": s[2], "to": d[2], "start": [s[0], s[1]], "dest": [d[0], d[1]]})
            result = await get_trip_info(
                (s[0], s[1]),
                (d[0], d[1]),
                custom_datetime=when,
                is_arrival=arrival,
                http_session=async_get_clientsession(self.hass),
                dbnav_session=async_get_dbnav_session(self.hass),
            )
            journeys = result.get("journeys") or {}
            for i in sorted(journeys, key=lambda k: int(k)):
                j = dict(journeys[i])
                dep = first_departure(j)
                j["key"] = "|".join(signature(j)) + "|" + (dep.isoformat() if dep else "")
                connections.append(j)
            if not connections:
                error = "Keine Verbindung gefunden"
        except ValueError as err:
            error = str(err)
        except TripSourcesUnavailable:
            error = "Keine Fahrplan-Quelle erreichbar"
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.exception("Search failed")
            error = f"Fehler: {err}"
        query["searched"] = searched
        self.results, self.query, self.error, self.searching = connections, query, error, False
        self._save()
        async_dispatcher_send(self.hass, SIGNAL_PLANNER)
        return {"connections": connections, "query": query, "error": error}

    # ---- pinned trips -----------------------------------------------------
    def find_trips(self, ref) -> list[dict]:
        """Trips for a reference: number, '#3', id, 'all', category or group."""
        text = str(ref if ref is not None else "").strip()
        low = text.lower().lstrip("#")
        if low == "all":
            return list(self.trips.values())
        if text in self.trips:
            return [self.trips[text]]
        out = [t for t in self.trips.values() if str(t.get("no")) == low]
        if out:
            return out
        return [
            t for t in self.trips.values()
            if low and (str(t.get("category", "")).lower() == low or str(t.get("group", "")).lower() == low)
        ]

    def is_pinned(self, journey: dict) -> bool:
        dep = first_departure(journey)
        if dep is None:
            return False
        local = dep.astimezone(API_TIME_ZONE)
        sig = signature(journey)
        for trip in self.trips.values():
            if trip["sig"] == sig and trip["time"] == local.strftime("%H:%M") and local.weekday() in trip["days"]:
                return True
        return False

    async def async_pin(self, index: int | None = None, category=None, group=None, lead=None, alerts=None,
                        journey: dict | None = None, origin: dict | None = None) -> dict | None:
        """Pin a connection. Same trip again on its weekday = remove that weekday.

        Either index (1-based number of the search results) or journey plus
        origin ({"start": [lat, lon], "dest": [lat, lon], "from": label,
        "to": label}, e.g. a connection of a route sensor).
        """
        async with self._lock:
            if journey is None:
                if index is None or not 1 <= int(index) <= len(self.results):
                    raise ValueError(f"Kein Ergebnis Nr. {index}")
                journey = self.results[int(index) - 1]
                origin = self.query
            origin = origin or {}
            dep = first_departure(journey)
            if dep is None:
                raise ValueError("Verbindung ohne Abfahrtszeit")
            local = dep.astimezone(API_TIME_ZONE)
            weekday = local.weekday()
            hhmm = local.strftime("%H:%M")
            sig = signature(journey)
            fields = self._fields(category, group, lead, alerts)

            for trip in list(self.trips.values()):
                if trip["sig"] == sig and trip["time"] == hhmm and trip["start"] == origin.get("start") and trip["dest"] == origin.get("dest"):
                    if weekday in trip["days"]:
                        trip["days"] = [d for d in trip["days"] if d != weekday]
                        if not trip["days"]:
                            self._remove(trip)
                            return None
                    else:
                        trip["days"] = sorted(trip["days"] + [weekday])
                        trip.update(fields)
                    self._changed(trip)
                    return trip

            trains = trains_of(journey)
            trip = {
                "id": uuid.uuid4().hex[:12],
                "no": self.next_no,
                "name": f"{' → '.join(sig)} · {hhmm}",
                "lines": " → ".join(t.get("Name") or "" for t in trains),
                "sig": sig,
                "time": hhmm,
                "days": [weekday],
                "start": origin.get("start"),
                "dest": origin.get("dest"),
                "start_label": origin.get("from"),
                "dest_label": origin.get("to"),
                "template": shift_journey(journey, 0),
                "template_date": local.date().isoformat(),
                "category": "",
                "group": "",
                "lead": int(self.opt(CONF_DEFAULT_LEAD, DEFAULT_DEFAULT_LEAD)),
                "alerts": True,
                "created": dt_util.now().isoformat(),
            }
            trip.update(fields)
            self.next_no += 1
            self.trips[trip["id"]] = trip
            self._save()
            async_dispatcher_send(self.hass, SIGNAL_TRIP_ADDED, trip["id"])
            async_dispatcher_send(self.hass, SIGNAL_PLANNER)
            return trip

    @staticmethod
    def _fields(category=None, group=None, lead=None, alerts=None, days=None, time=None) -> dict:
        out = {}
        if category is not None:
            out["category"] = str(category).strip()
        if group is not None:
            out["group"] = str(group).strip()
        if lead is not None and str(lead) != "":
            out["lead"] = max(0, int(float(lead)))
        if alerts is not None:
            out["alerts"] = alerts in (True, "on", "true", "True", 1, "1")
        if days is not None:
            names = [str(d).strip().lower()[:2] for d in (days if isinstance(days, list) else str(days).split(","))]
            lookup = {"mo": 0, "di": 1, "tu": 1, "mi": 2, "we": 2, "do": 3, "th": 3, "fr": 4, "sa": 5, "so": 6, "su": 6}
            parsed = sorted({lookup[n] if n in lookup else int(n) for n in names if n in lookup or n.isdigit()})
            if parsed:
                out["days"] = parsed
        if time is not None and re.match(r"^\d{1,2}:\d{2}", str(time)):
            h, m = str(time).split(":")[:2]
            out["time"] = f"{int(h):02d}:{int(m):02d}"
        return out

    def update_trips(self, ref, **kwargs) -> list[dict]:
        trips = self.find_trips(ref)
        fields = self._fields(**kwargs)
        for trip in trips:
            if "time" in fields and fields["time"] != trip["time"]:
                self.live.pop(trip["id"], None)
            trip.update(fields)
            if "time" in fields:
                trip["name"] = f"{' → '.join(trip['sig'])} · {trip['time']}"
            self._changed(trip)
        return trips

    def remove_trips(self, ref) -> int:
        trips = self.find_trips(ref)
        for trip in trips:
            self._remove(trip)
        return len(trips)

    @callback
    def _changed(self, trip: dict) -> None:
        self._save()
        async_dispatcher_send(self.hass, SIGNAL_TRIP_UPDATED, trip["id"])
        async_dispatcher_send(self.hass, SIGNAL_PLANNER)

    @callback
    def _remove(self, trip: dict) -> None:
        self.trips.pop(trip["id"], None)
        self.live.pop(trip["id"], None)
        self._save()
        async_dispatcher_send(self.hass, SIGNAL_TRIP_REMOVED, trip["id"])
        async_dispatcher_send(self.hass, SIGNAL_PLANNER)

    # ---- occurrences ------------------------------------------------------
    def template_departure(self, trip: dict) -> datetime | None:
        return first_departure(trip["template"])

    def occurrence(self, trip: dict, now: datetime | None = None):
        """(start of the next occurrence, journey for display, days shift)."""
        now = now or dt_util.now()
        tmpl_dep = self.template_departure(trip)
        if tmpl_dep is None:
            return None, trip["template"], 0
        tmpl_local = tmpl_dep.astimezone(API_TIME_ZONE)
        h, m = (int(x) for x in trip["time"].split(":"))
        minutes = (h * 60 + m) - (tmpl_local.hour * 60 + tmpl_local.minute)
        tmpl_end = parse_time(trip["template"].get("Arrival Time")) or tmpl_dep
        duration = tmpl_end - tmpl_dep
        today = now.astimezone(API_TIME_ZONE).date()
        for add in range(0, 8):
            day = today + timedelta(days=add)
            if day.weekday() not in trip["days"]:
                continue
            days = (day - tmpl_local.date()).days
            start = shift_wallclock(tmpl_dep, days, minutes)
            if add == 0 and self._live_end(trip, start, start + duration) + timedelta(minutes=15) < now:
                continue
            return start, shift_journey(trip["template"], days, minutes), days
        return None, trip["template"], 0

    def _live_end(self, trip: dict, start: datetime, planned_end: datetime) -> datetime:
        """Arrival of this occurrence: the live (delayed) one if it is later."""
        live = self.live.get(trip["id"])
        if live and live.get("start") == start.isoformat():
            real = parse_time((live.get("journey") or {}).get("Arrival Time Real"))
            if real and real > planned_end:
                return real
        return planned_end

    def display(self, trip: dict) -> dict:
        """Journey attributes for the card plus trip info."""
        start, journey, _ = self.occurrence(trip)
        live = self.live.get(trip["id"])
        if live and start and live.get("start") == start.isoformat() and live.get("journey"):
            journey = live["journey"]
        status = live.get("status") if live and start and live.get("start") == start.isoformat() else None
        position = live.get("position") if status else None
        near = live.get("approach") if status else None
        checked = live.get("checked") if live and start and live.get("start") == start.isoformat() else None
        dep_real = first_departure_real(journey) or start
        leave = dep_real - timedelta(minutes=int(trip.get("lead", 0))) if dep_real else None
        return {
            **journey,
            "db_info_plus_trip": True,
            "trip_id": trip["id"],
            "trip_no": trip["no"],
            "trip_name": trip["name"],
            "category": trip.get("category", ""),
            "group": trip.get("group", ""),
            "days": trip["days"],
            "days_text": " ".join(DAY_NAMES[d] for d in trip["days"]),
            "time": trip["time"],
            "lead": trip.get("lead", 0),
            "alerts": trip.get("alerts", True),
            "start_label": trip.get("start_label"),
            "dest_label": trip.get("dest_label"),
            "date": start.astimezone(API_TIME_ZONE).date().isoformat() if start else None,
            "status": status or ("planned" if start else "none"),
            "position": position,
            "approach": near,
            "checked": checked,
            "leave_time": format_time(leave),
            "paused": self.paused,
        }

    # ---- monitoring -------------------------------------------------------
    async def _async_tick(self, _now) -> None:
        if self.paused:
            return
        now = dt_util.now()
        window = timedelta(minutes=int(self.opt(CONF_WINDOW, DEFAULT_WINDOW)))
        interval = timedelta(minutes=int(self.opt(CONF_CHECK_INTERVAL, DEFAULT_CHECK_INTERVAL)))
        due = []
        for trip in list(self.trips.values()):
            start, journey, _ = self.occurrence(trip, now)
            if start is None:
                continue
            end = self._live_end(trip, start, parse_time(journey.get("Arrival Time")) or start)
            if not (start - window <= now <= end + timedelta(minutes=10)):
                continue
            if trip["id"] in self._checking:
                continue  # the previous check of this trip is still running
            # check every minute in the last 20 min before leaving, else every interval
            near = start - timedelta(minutes=int(trip.get("lead", 0)) + 20) <= now <= end
            step = timedelta(seconds=55) if near else interval - timedelta(seconds=5)
            last = self._last_check.get(trip["id"])
            if last and now - last < step:
                continue
            due.append((trip, start, journey))
        if due:
            await asyncio.gather(*(self._async_check(t, s, j) for t, s, j in due))

    async def _async_check(self, trip: dict, start: datetime, planned: dict) -> None:
        self._checking.add(trip["id"])
        try:
            await self._async_check_trip(trip, start, planned)
        finally:
            self._checking.discard(trip["id"])

    async def _async_check_trip(self, trip: dict, start: datetime, planned: dict) -> None:
        self._last_check[trip["id"]] = dt_util.now()
        found = None
        error = None
        motis = self._motis.setdefault(trip["id"], {})
        for back in (20, 3):
            try:
                result = await get_trip_info(
                    tuple(trip["start"]),
                    tuple(trip["dest"]),
                    custom_datetime=start - timedelta(minutes=back),
                    motis_state=motis,
                    http_session=async_get_clientsession(self.hass),
                    dbnav_session=async_get_dbnav_session(self.hass),
                    include_stops=True,
                )
            except Exception as err:  # pylint: disable=broad-except
                error = str(err)
                continue
            for journey in (result.get("journeys") or {}).values():
                dep = first_departure(journey)
                if signature(journey) == trip["sig"] and dep and abs((dep - start).total_seconds()) <= 150:
                    found = journey
                    break
            if found:
                break
        near = None
        if found is not None:
            near = await self._async_approach(trip, found)
        self._apply(trip, start, planned, found, error, near)

    async def _async_approach(self, trip: dict, found: dict) -> dict | None:
        """Position of the first vehicle while you are waiting for it."""
        trains = trains_of(found)
        if not trains:
            return None
        first = trains[0]
        trip_id = first.get("Trip Id")
        dep = parse_time(first.get("Departure Time Real")) or parse_time(first.get("Departure Time"))
        now = dt_util.now()
        if not trip_id or dep is None:
            return None
        lead = int(trip.get("lead", 0))
        if not (dep - timedelta(minutes=lead + APPROACH_BEFORE) <= now <= dep + timedelta(minutes=2)):
            return None
        try:
            run = await get_vehicle_run(async_get_dbnav_session(self.hass), trip_id)
        except Exception:  # pylint: disable=broad-except
            _LOGGER.debug("Vehicle run of %s could not be loaded", trip.get("name"), exc_info=True)
            return None
        return approach(run, first, now) if run else None

    @callback
    def _apply(self, trip: dict, start: datetime, planned: dict, found: dict | None, error, near: dict | None = None) -> None:
        now = dt_util.now()
        prev = self.live.get(trip["id"]) or {}
        if prev.get("start") != start.isoformat():
            prev = {}
        threshold = int(self.opt(CONF_DELAY_THRESHOLD, DEFAULT_DELAY_THRESHOLD))
        soon_min = int(self.opt(CONF_LEAVE_SOON, DEFAULT_LEAVE_SOON))

        lang = self.language
        tx = texts(lang)

        # failed checks in a row (sources not reachable)
        fails = int(prev.get("fails", 0)) + 1 if (found is None and error) else 0
        nodata_due = fails >= NO_DATA_AFTER and not prev.get("nodata")

        if found is None and error and prev.get("journey"):
            # sources not reachable: keep the last known state
            live = dict(prev, fails=fails, nodata=prev.get("nodata", False) or nodata_due, checked=now.isoformat())
            self.live[trip["id"]] = live
            if nodata_due:
                self._save()
            async_dispatcher_send(self.hass, SIGNAL_TRIP_UPDATED, trip["id"])
            if nodata_due:
                ref = self._trip_ref(trip, trains_of(prev["journey"]), tx)
                self._alert(trip, [tx["nodata_msg"].format(trip=ref["msg"])],
                            [tx["nodata_speech"].format(trip=ref["say"])], ["no_data"], prev.get("status") or "unknown")
            return

        journey = found or prev.get("journey") or planned
        trains = trains_of(journey)
        delays = [delay_minutes(t.get("Departure Time"), t.get("Departure Time Real")) for t in trains]
        problems = str(journey.get("Problems") or "")
        end = parse_time(journey.get("Arrival Time Real")) or parse_time(journey.get("Arrival Time")) or start
        dep_real = first_departure_real(journey) or start

        position = locate(trains, now) if found is not None else prev.get("position")
        if position:
            near = None  # on board: the normal position takes over
        elif found is None:
            near = prev.get("approach")

        if found is None:
            if not error and prev.get("found"):
                status = "missing"
            else:
                status = prev.get("status") or "unknown"
        elif "CANCELED" in problems:
            status = "cancelled"
        elif "CHANGE_NOT_ACCESSIBLE" in problems:
            status = "connection"
        elif now > end + timedelta(minutes=5):
            status = "done"
        elif position:
            status = "underway"
        elif now > dep_real + timedelta(minutes=1):
            # departure time passed, but no live data confirms it yet
            status = "due"
        elif delays and max(delays) >= threshold:
            status = "delayed"
        else:
            status = "ok"

        lead = int(trip.get("lead", 0))
        leave = dep_real - timedelta(minutes=lead)
        leave_in = int((leave - now).total_seconds() // 60)

        msgs, speech, kinds = [], [], []
        first_run = not prev
        active = status not in ("cancelled", "done", "underway", "missing", "due")
        send_soon = active and not prev.get("soon") and 0 < leave_in <= soon_min
        send_now = active and not prev.get("now") and -3 <= leave_in <= 0
        trip_ref = self._trip_ref(trip, trains, tx)

        if nodata_due:
            msgs.append(tx["nodata_msg"].format(trip=trip_ref["msg"]))
            speech.append(tx["nodata_speech"].format(trip=trip_ref["say"]))
            kinds.append("no_data")
        elif fails == 0 and prev.get("nodata"):
            msgs.append(tx["data_ok_msg"].format(trip=trip_ref["msg"]))
            speech.append(tx["data_ok_speech"].format(trip=trip_ref["say"]))
            kinds.append("data_ok")

        # Delay alerts compare with the delay that was last ANNOUNCED for each
        # train (not with the previous check), so a delay that grows one
        # minute at a time still triggers an alert. "Delay alert from" is both
        # the minimum delay and the minimum change for a new alert.
        announced = list(prev.get("announced") or prev.get("delays") or [])
        announced += [0] * (len(trains) - len(announced))
        announced = announced[: len(trains)]
        if found is not None or status == "missing":
            for i, train in enumerate(trains):
                name = train.get("Name") or ""
                planned_dep = parse_time(train.get("Departure Time"))
                real_dep = parse_time(train.get("Departure Time Real")) or planned_dep
                if real_dep and real_dep < now - timedelta(minutes=1):
                    continue
                y = delays[i]
                x = announced[i]
                if first_run:
                    due = y >= threshold
                else:
                    due = y != x and (abs(y - x) >= threshold or x < threshold <= y or y < threshold <= x)
                if due:
                    announced[i] = y
                    msgs.append(tx["delay_msg"].format(
                        icon="✅" if y < threshold else "⏱️", name=name, planned=hm(planned_dep),
                        stop=train.get("Departure") or "",
                        delay=tx["delay_plus"].format(n=y) if y > 0 else tx["on_time"], real=hm(real_dep),
                    ))
                    kind = tx["kind"][kind_key(name)]
                    speech.append(
                        tx["delay_speech"].format(kind=kind, line=line_token(name), mins=tx["minutes"](y), real=hm(real_dep))
                        if y > 0 else tx["ontime_speech"].format(kind=kind, line=line_token(name), real=hm(real_dep))
                    )
                    kinds.append("delay")

            for key, cond in (
                ("cancel", status == "cancelled" and prev.get("status") != "cancelled"),
                ("missing", status == "missing" and prev.get("status") != "missing"),
                ("conn", status == "connection" and prev.get("status") != "connection"),
                ("ok", prev.get("status") in ("cancelled", "connection", "missing") and status in ("ok", "delayed")),
            ):
                if not cond:
                    continue
                if key == "cancel":
                    leg = next((tr for tr in trains[1:] if tr.get("Cancelled")), None)
                    if leg is not None:
                        when = parse_time(leg.get("Departure Time"))
                        msgs.append(tx["cancel_leg_msg"].format(leg=leg_ref(leg, tx, False, when), trip=trip_ref["msg"]))
                        speech.append(tx["cancel_leg_speech"].format(leg=leg_ref(leg, tx, True, when), trip=trip_ref["say"]))
                    else:
                        msgs.append(tx["cancel_msg"].format(trip=trip_ref["msg"]))
                        speech.append(tx["cancel_speech"].format(trip=trip_ref["say"]))
                elif key == "conn":
                    leg = risky_connection(trains)
                    if leg is not None:
                        when = parse_time(leg.get("Departure Time Real")) or parse_time(leg.get("Departure Time"))
                        stop = leg.get("Departure") or ""
                        msgs.append(tx["conn_msg"].format(leg=leg_ref(leg, tx, False, when), stop=stop))
                        speech.append(tx["conn_speech"].format(leg=leg_ref(leg, tx, True, when), stop=speak_stop(stop, lang)))
                    else:
                        msgs.append(tx["conn_trip_msg"].format(trip=trip_ref["msg"]))
                        speech.append(tx["conn_trip_speech"].format(trip=trip_ref["say"]))
                else:
                    msgs.append(tx[f"{key}_msg"].format(trip=trip_ref["msg"]))
                    speech.append(tx[f"{key}_speech"].format(trip=trip_ref["say"]))
                kinds.append({"cancel": "cancelled", "missing": "missing", "conn": "connection", "ok": "ok_again"}[key])
                break

        # connection: one minute before the connecting vehicle leaves (once
        # per transfer), so you hear on the first bus whether you still make it
        changes = list(prev.get("changes") or [])
        if found is not None and status not in ("cancelled", "missing", "done"):
            for i in range(1, len(trains)):
                if i in changes:
                    continue
                before, nxt = trains[i - 1], trains[i]
                arrive = parse_time(before.get("Arrival Time Real")) or parse_time(before.get("Arrival Time"))
                leave_at = parse_time(nxt.get("Departure Time Real")) or parse_time(nxt.get("Departure Time"))
                if leave_at is None or not (leave_at - timedelta(seconds=90) <= now < leave_at):
                    continue
                changes.append(i)
                n = max(1, round((leave_at - now).total_seconds() / 60))
                name = nxt.get("Name") or ""
                prev_name = before.get("Name") or ""
                stop = nxt.get("Departure") or before.get("Arrival") or ""
                platform = nxt.get("Departure Platform")
                msgs.append(tx["change_msg"].format(
                    n=n, stop=stop, name=name, dep=hm(leave_at),
                    platform=tx["platform"].format(p=platform) if platform else "",
                ))
                speech.append(tx["change_speech"].format(
                    mins=tx["minutes_in"](n), stop=speak_stop(stop, lang),
                    kind=tx["kind"][kind_key(name)], line=line_token(name), dep=hm(leave_at),
                ))
                if arrive is not None and arrive > leave_at:
                    msgs.append(tx["change_late_msg"].format(prev=prev_name, arr=hm(arrive)))
                    speech.append(tx["change_late_speech"].format(
                        prev_kind=tx["kind"][kind_key(prev_name)], prev_line=line_token(prev_name), arr=hm(arrive),
                    ))
                kinds.append("change")

        # arrival at the destination moved by 2+ minutes (compared with the
        # last announced arrival, at first with the planned one)
        arr_plan = parse_time(journey.get("Arrival Time"))
        arr_real = parse_time(journey.get("Arrival Time Real")) or arr_plan
        ann_arr = dt_util.parse_datetime(str(prev.get("ann_arr") or "")) or arr_plan
        if found is not None and status not in ("cancelled", "missing", "done") and arr_real and ann_arr and arr_plan:
            if abs((arr_real - ann_arr).total_seconds()) >= ARRIVAL_CHANGE * 60:
                ann_arr = arr_real
                if abs((arr_real - arr_plan).total_seconds()) < ARRIVAL_CHANGE * 60:
                    msgs.append(tx["arr_ok_msg"].format(arr=hm(arr_real)))
                    speech.append(tx["arr_ok_speech"].format(arr=hm(arr_real)))
                else:
                    msgs.append(tx["arr_msg"].format(arr=hm(arr_real), planned=hm(arr_plan)))
                    speech.append(tx["arr_speech"].format(arr=hm(arr_real), planned=hm(arr_plan)))
                kinds.append("arrival")

        if trains:
            t0 = trains[0]
            name0 = t0.get("Name") or ""
            stop0 = t0.get("Departure") or ""
            fmt = {
                "n": leave_in, "leave": hm(leave), "name": name0, "stop": stop0, "dep": hm(dep_real),
                "mins": tx["minutes_in"](leave_in), "kind": tx["kind"][kind_key(name0)], "line": line_token(name0),
            }
            spoken = dict(fmt, stop=speak_stop(stop0, lang))
            if send_soon:
                msgs.append(tx["soon_msg"].format(**fmt))
                speech.append(tx["soon_speech"].format(**spoken))
                kinds.append("leave_soon")
            elif send_now:
                msgs.append(tx["now_msg"].format(**fmt))
                speech.append(tx["now_speech"].format(**spoken))
                kinds.append("leave_now")

        self.live[trip["id"]] = {
            "start": start.isoformat(),
            "journey": journey,
            "found": bool(found) or prev.get("found", False),
            "status": status,
            "delays": delays,
            "announced": announced,
            "changes": changes,
            "ann_arr": ann_arr.isoformat() if ann_arr else None,
            "fails": fails,
            "nodata": nodata_due or (prev.get("nodata", False) and fails > 0),
            "position": position,
            "approach": near,
            "soon": prev.get("soon", False) or send_soon or send_now,
            "now": prev.get("now", False) or send_now,
            "checked": now.isoformat(),
        }
        new = self.live[trip["id"]]
        if msgs or not prev or any(prev.get(k) != new.get(k) for k in PERSIST_KEYS):
            self._save()
        async_dispatcher_send(self.hass, SIGNAL_TRIP_UPDATED, trip["id"])
        async_dispatcher_send(self.hass, SIGNAL_PLANNER)

        if msgs:
            self._alert(trip, msgs, speech, kinds, status)

    @staticmethod
    def _trip_ref(trip: dict, trains: list[dict], tx: dict) -> dict:
        """'Bus 919 um 11:30': names the trip when several trips are watched."""
        first = trains[0] if trains else None
        if not first:
            return {"msg": trip["name"], "say": trip["name"]}
        when = parse_time(first.get("Departure Time"))
        return {"msg": leg_ref(first, tx, False, when), "say": leg_ref(first, tx, True, when)}

    @callback
    def _alert(self, trip: dict, msgs: list[str], speech: list[str], kinds: list[str], status: str) -> None:
        title = f"🔔 #{trip['no']} {trip['name']}"
        entity_id = er.async_get(self.hass).async_get_entity_id("sensor", DOMAIN, f"{DOMAIN}_trip_{trip['id']}_sensor")
        data = {
            "entity_id": entity_id,
            "trip_no": trip["no"],
            "trip_id": trip["id"],
            "trip_name": trip["name"],
            "category": trip.get("category", ""),
            "group": trip.get("group", ""),
            "kinds": kinds,
            "status": status,
            "title": title,
            "message": "\n".join(msgs),
            "speech": " ".join(speech),
            "alerts": trip.get("alerts", True),
        }
        self.hass.bus.async_fire(EVENT_ALERT, data)
        if not trip.get("alerts", True):
            return
        self.deliver(title, data["message"], data["speech"], tag=None)

    # ---- delivery ------------------------------------------------------------
    @property
    def language(self) -> str:
        return str(self.opt(CONF_LANGUAGE, "") or self.hass.config.language or "de")[:2].lower()

    @callback
    def deliver(self, title: str, message: str, speech: str, tag: str | None = None) -> None:
        """Send a push message and / or speak the text, as set in the settings."""

        async def _call(domain, service, payload):
            try:
                await self.hass.services.async_call(domain, service, payload, blocking=True)
            except Exception as err:  # pylint: disable=broad-except
                _LOGGER.warning("DB Info Plus: %s.%s failed: %s", domain, service, err)

        if self.opt(CONF_PUSH_ON, True):
            for notify in as_list(self.opt(CONF_NOTIFY, "")):
                domain, _, service = notify.partition(".")
                if not service:
                    domain, service = "notify", domain
                self.hass.async_create_task(_call(domain, service, {
                    "title": title,
                    "message": message,
                    "data": push_data(tag),
                }))
        if not speech or not self.opt(CONF_VOICE_ON, True):
            return
        mode = self.opt(CONF_VOICE_MODE, "script" if self.opt(CONF_VOICE, "") else "tts")
        if mode == "script":
            for script in as_list(self.opt(CONF_VOICE, "")):
                self.hass.async_create_task(
                    _call("script", "turn_on", {"entity_id": script, "variables": {"message": speech}})
                )
        else:
            tts = str(self.opt(CONF_TTS_ENTITY, "") or "").strip()
            players = as_list(self.opt(CONF_TTS_TARGETS, []))
            if tts and players:
                payload = {"entity_id": tts, "media_player_entity_id": players, "message": speech, "cache": True}
                voice = str(self.opt(CONF_TTS_VOICE, "") or "").strip()
                if voice:
                    payload["options"] = {"voice": voice}
                self.hass.async_create_task(_call("tts", "speak", payload))

    @callback
    def send_test(self) -> None:
        tx = texts(self.language)
        self.hass.bus.async_fire(EVENT_ALERT, {"kinds": ["test"], "title": tx["test_title"], "message": tx["test_msg"], "speech": tx["test_speech"], "alerts": True})
        self.deliver(tx["test_title"], tx["test_msg"], tx["test_speech"], tag=f"{DOMAIN}_test")

    # ---- settings ------------------------------------------------------------
    def settings(self) -> dict:
        return {
            **{key: self.opt(key, default) for key, default in SETTINGS_DEFAULTS.items()},
            "fetching": not self.paused,
        }

    @callback
    def update_settings(self, values: dict) -> dict:
        if "fetching" in values:
            control = get_control(self.hass)
            if control is not None:
                control.set_master(bool(values["fetching"]))
        options = dict(self.entry.options)
        for key, value in values.items():
            if key not in SETTINGS_DEFAULTS:
                continue
            options[key] = value
        self.hass.config_entries.async_update_entry(self.entry, options=options)
        async_dispatcher_send(self.hass, SIGNAL_PLANNER)
        return self.settings()


def as_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return [str(v).strip() for v in value if str(v).strip()]
