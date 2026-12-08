"""Diagnostics download (Settings > Devices & services > DB Info Plus > ⋮)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_ENTRY_TYPE, ENTRY_TYPE_PLANNER
from .control import get_control

TO_REDACT = {"latitude", "longitude", "lat", "lon", "start", "dest", "me", "notify_service", "from", "to"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    control = get_control(hass)
    result: dict[str, Any] = {
        "entry": {"title": entry.title, "data": dict(entry.data), "options": async_redact_data(dict(entry.options), TO_REDACT)},
        "control": {"master": control.master, "routes": control.routes} if control else None,
    }
    runtime = getattr(entry, "runtime_data", None)
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PLANNER:
        if runtime is not None:
            result["planner"] = {
                "paused": runtime.paused,
                "trips": async_redact_data(list(runtime.trips.values()), TO_REDACT),
                "live": {
                    trip_id: {k: v for k, v in live.items() if k != "journey"}
                    for trip_id, live in runtime.live.items()
                },
                "last_error": runtime.error,
            }
        return result
    if runtime is not None:
        data = runtime.data or {}
        journeys = data.get("journeys") if isinstance(data, dict) else None
        result["route"] = {
            "paused": runtime.paused,
            "update_interval": str(runtime.update_interval),
            "last_update_success": runtime.last_update_success,
            "last_exception": repr(runtime.last_exception) if runtime.last_exception else None,
            "connections": len(journeys or {}),
            "sources": sorted({str(j.get("Source")) for j in (journeys or {}).values() if isinstance(j, dict)}),
        }
    return result
