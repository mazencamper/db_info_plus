"""Data fetching control: one master switch plus one switch per route.

While fetching is paused nothing is downloaded in the background:
route connections keep their last values and the monitoring of saved
trips (and therefore their alerts) stops. Manual actions - the refresh
button of a route, the refresh_all service and a search - still work.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .const import DOMAIN, SIGNAL_CONTROL

STORE_VERSION = 1


class FetchControl:
    """Holds the master switch and the per-route auto-update switches."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store = Store(hass, STORE_VERSION, f"{DOMAIN}.control")
        self.master = True
        self.routes: dict[str, bool] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.master = bool(data.get("master", True))
        self.routes = {str(k): bool(v) for k, v in (data.get("routes") or {}).items()}

    def _data(self) -> dict:
        return {"master": self.master, "routes": self.routes}

    async def async_flush(self) -> None:
        await self._store.async_save(self._data())

    def route_enabled(self, entry_id: str) -> bool:
        """The route's own auto-update switch (ignores the master switch)."""
        return self.routes.get(entry_id, True)

    def route_active(self, entry_id: str) -> bool:
        """True if this route may fetch on its own schedule."""
        return self.master and self.route_enabled(entry_id)

    @callback
    def set_master(self, value: bool) -> None:
        value = bool(value)
        if value == self.master:
            return
        self.master = value
        self._changed()

    @callback
    def set_route(self, entry_id: str, value: bool) -> None:
        value = bool(value)
        if value == self.route_enabled(entry_id):
            return
        self.routes[entry_id] = value
        self._changed()

    @callback
    def _changed(self) -> None:
        self._store.async_delay_save(self._data, 1)
        async_dispatcher_send(self.hass, SIGNAL_CONTROL)


def get_control(hass: HomeAssistant) -> FetchControl | None:
    return hass.data.get(DOMAIN, {}).get("control")


def fetching_active(hass: HomeAssistant, entry_id: str | None = None) -> bool:
    """Master switch (and the route's switch when entry_id is given)."""
    control = get_control(hass)
    if control is None:
        return True
    return control.route_active(entry_id) if entry_id else control.master
