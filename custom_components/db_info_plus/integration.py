from __future__ import annotations

import asyncio
import logging

import voluptuous as vol

import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import CONF_DESTINATION, CONF_ENTRY_TYPE, CONF_START, DOMAIN, ENTRY_TYPE_PLANNER
from .control import FetchControl
from .coordinator import DBInfoUpdateCoordinator
from .sessions import async_close_dbnav_session

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = ["sensor", "button", "datetime", "switch"]
PLANNER_PLATFORMS: list[str] = ["sensor", "button", "datetime", "switch", "number", "text", "select"]

# This integration is only ever set up via a config entry (config_flow in
# manifest.json); it has no YAML configuration options. async_setup below
# exists only to register the services.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _is_planner(entry: ConfigEntry) -> bool:
    return entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PLANNER


def _planner(hass: HomeAssistant):
    for entry in hass.config_entries.async_entries(DOMAIN):
        if _is_planner(entry) and entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data
    raise HomeAssistantError("DB Info Plus: kein Fahrtplaner eingerichtet")


def get_planner(hass: HomeAssistant):
    """The loaded journey planner, or None."""
    try:
        return _planner(hass)
    except HomeAssistantError:
        return None


def _route_connection(hass: HomeAssistant, entity_id: str) -> tuple[dict, dict]:
    """Journey and start/destination of a route connection sensor."""
    reg = er.async_get(hass)
    ent = reg.async_get(entity_id)
    entry = hass.config_entries.async_get_entry(ent.config_entry_id) if ent and ent.config_entry_id else None
    if ent is None or ent.platform != DOMAIN or entry is None or _is_planner(entry):
        raise HomeAssistantError(f"{entity_id} ist keine Verbindung einer DB Info Plus Route")
    try:
        index = int(str(ent.unique_id).rsplit("_", 1)[1]) - 1
    except (IndexError, ValueError) as err:
        raise HomeAssistantError(f"{entity_id} ist keine Verbindung einer DB Info Plus Route") from err
    coordinator = getattr(entry, "runtime_data", None)
    journey = ((getattr(coordinator, "data", None) or {}).get("journeys") or {}).get(index)
    if not journey:
        raise HomeAssistantError(f"{entity_id}: keine Verbindung vorhanden")
    places = []
    for key in (CONF_START, CONF_DESTINATION):
        state = hass.states.get(entry.data.get(key) or "")
        if state is None or "latitude" not in state.attributes or "longitude" not in state.attributes:
            raise HomeAssistantError(f"{entry.data.get(key)} hat keine Koordinaten")
        places.append(([float(state.attributes["latitude"]), float(state.attributes["longitude"])], state.name))
    origin = {"start": places[0][0], "dest": places[1][0], "from": places[0][1], "to": places[1][1]}
    return dict(journey), origin


def _trip_summary(trip: dict) -> dict:
    return {k: trip.get(k) for k in ("no", "id", "name", "time", "days", "category", "group", "lead", "alerts")}


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the db_info_plus integration (global setup: services)."""
    control = FetchControl(hass)
    await control.async_load()
    hass.data.setdefault(DOMAIN, {})["control"] = control

    async def async_refresh_all(call: ServiceCall) -> None:
        """Refresh all route coordinators at once (also while paused)."""
        entries = [e for e in hass.config_entries.async_entries(DOMAIN) if not _is_planner(e)]
        coordinators = (getattr(entry, "runtime_data", None) for entry in entries)
        await asyncio.gather(*(c.async_manual_refresh() for c in coordinators if c is not None))

    hass.services.async_register(DOMAIN, "refresh_all", async_refresh_all)

    async def async_search(call: ServiceCall) -> ServiceResponse:
        planner = _planner(hass)
        data = call.data
        for key, field in (("from", "start"), ("to", "destination")):
            if data.get(field):
                planner.inputs[key] = data[field]
        if "time" in data:
            when = data["time"]
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt_util.get_default_time_zone())
            planner.inputs["time"] = when
        if "arrival" in data:
            planner.inputs["arrival"] = bool(data["arrival"])
        return await planner.async_search()

    hass.services.async_register(
        DOMAIN, "search", async_search,
        schema=vol.Schema({
            vol.Optional("start"): cv.string,
            vol.Optional("destination"): cv.string,
            vol.Optional("time"): cv.datetime,
            vol.Optional("arrival"): cv.boolean,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    trip_fields = {
        vol.Optional("category"): vol.Any(None, cv.string),
        vol.Optional("group"): vol.Any(None, cv.string),
        vol.Optional("lead"): vol.Any(None, vol.Coerce(int)),
        vol.Optional("alerts"): vol.Any(None, cv.boolean),
    }

    async def async_pin(call: ServiceCall) -> ServiceResponse:
        planner = _planner(hass)
        journey = origin = None
        if call.data.get("entity_id"):
            journey, origin = _route_connection(hass, call.data["entity_id"])
        elif call.data.get("index") is None:
            raise HomeAssistantError("index oder entity_id angeben")
        try:
            trip = await planner.async_pin(
                call.data.get("index"),
                journey=journey,
                origin=origin,
                category=call.data.get("category"),
                group=call.data.get("group"),
                lead=call.data.get("lead"),
                alerts=call.data.get("alerts"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        return {"trip": _trip_summary(trip) if trip else None}

    hass.services.async_register(
        DOMAIN, "pin", async_pin,
        schema=vol.Schema({
            vol.Optional("index"): vol.Coerce(int),
            vol.Optional("entity_id"): cv.entity_id,
            **trip_fields,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def async_update_trip(call: ServiceCall) -> ServiceResponse:
        planner = _planner(hass)
        fields = {k: call.data[k] for k in ("category", "group", "lead", "alerts", "days", "time") if k in call.data}
        trips = planner.update_trips(call.data["trip"], **fields)
        return {"trips": [_trip_summary(t) for t in trips]}

    hass.services.async_register(
        DOMAIN, "update_trip", async_update_trip,
        schema=vol.Schema({
            vol.Required("trip"): cv.string,
            **trip_fields,
            vol.Optional("days"): vol.Any(cv.string, [vol.Any(cv.string, int)]),
            vol.Optional("time"): cv.string,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def async_set_alerts(call: ServiceCall) -> ServiceResponse:
        planner = _planner(hass)
        mode = str(call.data.get("alerts", "toggle")).lower()
        trips = planner.find_trips(call.data["trip"])
        for trip in trips:
            new = (not trip.get("alerts", True)) if mode == "toggle" else mode in ("on", "true", "1")
            planner.update_trips(trip["id"], alerts=new)
        return {"trips": [_trip_summary(t) for t in trips]}

    hass.services.async_register(
        DOMAIN, "set_alerts", async_set_alerts,
        schema=vol.Schema({vol.Required("trip"): cv.string, vol.Optional("alerts", default="toggle"): cv.string}),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def async_unpin(call: ServiceCall) -> ServiceResponse:
        planner = _planner(hass)
        return {"removed": planner.remove_trips(call.data["trip"])}

    hass.services.async_register(
        DOMAIN, "unpin", async_unpin,
        schema=vol.Schema({vol.Required("trip"): cv.string}),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def async_set_settings(call: ServiceCall) -> ServiceResponse:
        planner = _planner(hass)
        return {"settings": planner.update_settings(dict(call.data))}

    hass.services.async_register(
        DOMAIN, "set_settings", async_set_settings,
        schema=vol.Schema({
            vol.Optional("fetching"): cv.boolean,
            vol.Optional("push_on"): cv.boolean,
            vol.Optional("notify_service"): vol.Any(cv.string, [cv.string]),
            vol.Optional("voice_on"): cv.boolean,
            vol.Optional("voice_mode"): vol.In(["script", "tts"]),
            vol.Optional("voice_script"): vol.Any(cv.string, [cv.string]),
            vol.Optional("tts_entity"): cv.string,
            vol.Optional("tts_targets"): vol.Any(cv.string, [cv.string]),
            vol.Optional("tts_voice"): cv.string,
            vol.Optional("language"): vol.In(["", "de", "en"]),
            vol.Optional("me"): cv.string,
            vol.Optional("default_lead"): vol.All(vol.Coerce(int), vol.Range(min=0, max=90)),
            vol.Optional("leave_soon"): vol.All(vol.Coerce(int), vol.Range(min=0, max=60)),
            vol.Optional("delay_threshold"): vol.All(vol.Coerce(int), vol.Range(min=1, max=60)),
            vol.Optional("check_interval"): vol.All(vol.Coerce(int), vol.Range(min=1, max=30)),
            vol.Optional("window"): vol.All(vol.Coerce(int), vol.Range(min=15, max=240)),
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def async_test_alert(call: ServiceCall) -> None:
        _planner(hass).send_test()

    hass.services.async_register(DOMAIN, "test_alert", async_test_alert)

    async def async_set_fetching(call: ServiceCall) -> None:
        """Pause / resume fetching for everything, or for some routes only."""
        mode = str(call.data.get("fetching", "toggle")).lower()
        targets = call.data.get("route")
        if not targets:
            new = (not control.master) if mode == "toggle" else mode in ("on", "true", "1")
            control.set_master(new)
            return
        wanted = [str(t).lower() for t in (targets if isinstance(targets, list) else [targets])]
        for entry in hass.config_entries.async_entries(DOMAIN):
            if _is_planner(entry):
                continue
            if entry.entry_id.lower() in wanted or entry.title.lower() in wanted:
                current = control.route_enabled(entry.entry_id)
                new = (not current) if mode == "toggle" else mode in ("on", "true", "1")
                control.set_route(entry.entry_id, new)

    hass.services.async_register(
        DOMAIN, "set_fetching", async_set_fetching,
        schema=vol.Schema({
            vol.Optional("fetching", default="toggle"): cv.string,
            vol.Optional("route"): vol.Any(cv.string, [cv.string]),
        }),
    )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up db_info_plus from a config entry."""
    if _is_planner(entry):
        from .planner import Planner

        planner = Planner(hass, entry)
        await planner.async_load()
        entry.runtime_data = planner
        await hass.config_entries.async_forward_entry_setups(entry, PLANNER_PLATFORMS)
        planner.async_start()
        entry.async_on_unload(planner.async_stop)
        entry.async_on_unload(entry.add_update_listener(_async_planner_options))
        return True

    coordinator = DBInfoUpdateCoordinator(hass, entry)

    # Always fetch once at start-up (also while paused), so the cards are
    # not empty after a restart; after that the switches decide.
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    coordinator.async_start_control()
    entry.async_on_unload(coordinator.async_stop_control)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Without this, changed options (e.g. the update interval) would only
    # take effect after a Home Assistant restart.
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a db_info_plus config entry."""
    platforms = PLANNER_PLATFORMS if _is_planner(entry) else PLATFORMS
    if _is_planner(entry) and getattr(entry, "runtime_data", None) is not None:
        await entry.runtime_data.async_flush()
    unload_ok = await hass.config_entries.async_unload_platforms(entry, platforms)

    # The curl_cffi session is shared by all entries, so it is only closed
    # once the last loaded entry goes away (a reload opens a new one).
    if unload_ok and not any(
        other.entry_id != entry.entry_id and other.state is ConfigEntryState.LOADED
        for other in hass.config_entries.async_entries(DOMAIN)
    ):
        await async_close_dbnav_session(hass)

    return unload_ok


async def _async_planner_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Planner settings changed: no reload needed, just refresh the entities."""
    from homeassistant.helpers.dispatcher import async_dispatcher_send

    from .const import SIGNAL_PLANNER

    async_dispatcher_send(hass, SIGNAL_PLANNER)


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry after its options changed."""
    await hass.config_entries.async_reload(entry.entry_id)
