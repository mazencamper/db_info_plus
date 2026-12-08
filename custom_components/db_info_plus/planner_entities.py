"""Entities of the journey planner entry (search inputs, results, pinned trips)."""

from __future__ import annotations

from datetime import datetime
import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.components.datetime import DateTimeEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SIGNAL_PLANNER, SIGNAL_TRIP_ADDED, SIGNAL_TRIP_REMOVED, SIGNAL_TRIP_UPDATED
from .planner import Planner, first_departure_real, parse_time

_LOGGER = logging.getLogger(__name__)

NONE_OPTION = "—"


def planner_device(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        translation_key="planner",
        manufacturer="DB Info Plus",
        entry_type=DeviceEntryType.SERVICE,
    )


def trip_device(entry: ConfigEntry, trip: dict) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"trip_{trip['id']}")},
        translation_key="trip",
        translation_placeholders={"no": str(trip["no"])},
        model=trip.get("name"),
        manufacturer="DB Info Plus",
        entry_type=DeviceEntryType.SERVICE,
        via_device=(DOMAIN, entry.entry_id),
    )


# --------------------------------------------------------------------------
# base classes
# --------------------------------------------------------------------------
class PlannerEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, key: str, name: str | None, icon: str | None = None) -> None:
        self.entry = entry
        self.planner: Planner = entry.runtime_data
        self._attr_unique_id = f"{DOMAIN}_{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = planner_device(entry)
        if icon:
            self._attr_icon = icon

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_PLANNER, self._update))

    @callback
    def _update(self) -> None:
        self.async_write_ha_state()


class TripEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, trip_id: str, key: str, name: str | None, icon: str | None = None) -> None:
        self.entry = entry
        self.planner: Planner = entry.runtime_data
        self.trip_id = trip_id
        self._attr_unique_id = f"{DOMAIN}_trip_{trip_id}_{key}"
        if name is None:
            self._attr_name = None
        else:
            self._attr_translation_key = f"trip_{key}"
        self._attr_device_info = trip_device(entry, self.trip)
        if icon:
            self._attr_icon = icon

    @property
    def trip(self) -> dict:
        return self.planner.trips.get(self.trip_id) or {}

    @property
    def available(self) -> bool:
        return self.trip_id in self.planner.trips

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_TRIP_UPDATED, self._updated))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_TRIP_REMOVED, self._removed))

    @callback
    def _updated(self, trip_id: str) -> None:
        if trip_id == self.trip_id:
            self.async_write_ha_state()

    @callback
    def _removed(self, trip_id: str) -> None:
        if trip_id != self.trip_id:
            return
        registry = er.async_get(self.hass)
        if self.entity_id and registry.async_get(self.entity_id):
            registry.async_remove(self.entity_id)
        else:
            self.hass.async_create_task(self.async_remove(force_remove=True))
        devices = dr.async_get(self.hass)
        device = devices.async_get_device(identifiers={(DOMAIN, f"trip_{trip_id}")})
        if device:
            devices.async_remove_device(device.id)


def _trip_adder(hass, entry, async_add_entities, factory) -> None:
    """Add entities for all current trips and for every trip pinned later."""
    planner: Planner = entry.runtime_data
    async_add_entities([e for trip_id in planner.trips for e in factory(entry, trip_id)])

    @callback
    def _added(trip_id: str) -> None:
        async_add_entities(factory(entry, trip_id))

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_TRIP_ADDED, _added))


# --------------------------------------------------------------------------
# sensor
# --------------------------------------------------------------------------
class ResultsSensor(PlannerEntity, SensorEntity):
    def __init__(self, entry):
        super().__init__(entry, "results", "Ergebnisse", "mdi:map-search")

    @property
    def native_value(self):
        return "suche" if self.planner.searching else len(self.planner.results)

    @property
    def extra_state_attributes(self):
        connections = []
        for i, journey in enumerate(self.planner.results):
            connections.append({**journey, "index": i + 1, "pinned": self.planner.is_pinned(journey)})
        return {
            "db_info_plus_results": True,
            "connections": connections,
            "query": self.planner.query,
            "error": self.planner.error,
            "searching": self.planner.searching,
            "default_lead": int(self.planner.opt("default_lead", 5)),
        }


class TripSensor(TripEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, entry, trip_id):
        super().__init__(entry, trip_id, "sensor", None, "mdi:bus-clock")

    @property
    def native_value(self) -> datetime | None:
        if not self.trip:
            return None
        info = self.planner.display(self.trip)
        trains_first = first_departure_real(info)
        return trains_first or parse_time(info.get("Departure Time"))

    @property
    def extra_state_attributes(self):
        if not self.trip:
            return {}
        return self.planner.display(self.trip)


class SettingsSensor(PlannerEntity, SensorEntity):
    """All alert settings as attributes (read by the settings card)."""

    def __init__(self, entry):
        super().__init__(entry, "settings", "Einstellungen", "mdi:cog")

    @property
    def native_value(self):
        s = self.planner.settings()
        return "on" if (s["push_on"] or s["voice_on"]) else "off"

    @property
    def extra_state_attributes(self):
        return {"db_info_plus_settings": True, **self.planner.settings(), "effective_language": self.planner.language}


async def setup_sensor(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    async_add_entities([ResultsSensor(entry), SettingsSensor(entry)])
    _trip_adder(hass, entry, async_add_entities, lambda e, t: [TripSensor(e, t)])


# --------------------------------------------------------------------------
# switch
# --------------------------------------------------------------------------
class ArrivalSwitch(PlannerEntity, SwitchEntity):
    def __init__(self, entry):
        super().__init__(entry, "arrival", "Ankunftszeit verwenden", "mdi:clock-end")

    @property
    def is_on(self):
        return bool(self.planner.inputs["arrival"])

    async def async_turn_on(self, **kwargs):
        self.planner.set_input("arrival", True)

    async def async_turn_off(self, **kwargs):
        self.planner.set_input("arrival", False)


class TripAlertsSwitch(TripEntity, SwitchEntity):
    def __init__(self, entry, trip_id):
        super().__init__(entry, trip_id, "alerts", "Erinnerungen", "mdi:bell-ring")

    @property
    def is_on(self):
        return bool(self.trip.get("alerts", True))

    @property
    def icon(self):
        return "mdi:bell-ring" if self.is_on else "mdi:bell-off-outline"

    async def async_turn_on(self, **kwargs):
        self.planner.update_trips(self.trip_id, alerts=True)

    async def async_turn_off(self, **kwargs):
        self.planner.update_trips(self.trip_id, alerts=False)


class SettingSwitch(PlannerEntity, SwitchEntity):
    def __init__(self, entry, key, name, icon):
        super().__init__(entry, key, name, icon)
        self._key = key

    @property
    def is_on(self):
        return bool(self.planner.settings()[self._key])

    async def async_turn_on(self, **kwargs):
        self.planner.update_settings({self._key: True})

    async def async_turn_off(self, **kwargs):
        self.planner.update_settings({self._key: False})


class FetchingSwitch(PlannerEntity, SwitchEntity):
    """Master switch: all automatic data fetching of the integration on/off."""

    def __init__(self, entry):
        super().__init__(entry, "data_fetching", "Datenabruf", None)

    @property
    def is_on(self):
        return not self.planner.paused

    @property
    def icon(self):
        return "mdi:cloud-sync" if self.is_on else "mdi:cloud-off-outline"

    async def async_turn_on(self, **kwargs):
        self.planner.update_settings({"fetching": True})

    async def async_turn_off(self, **kwargs):
        self.planner.update_settings({"fetching": False})


async def setup_switch(hass, entry, async_add_entities) -> None:
    async_add_entities([
        FetchingSwitch(entry),
        ArrivalSwitch(entry),
        SettingSwitch(entry, "push_on", "Push-Benachrichtigung", "mdi:cellphone-message"),
        SettingSwitch(entry, "voice_on", "Sprachansage", "mdi:account-voice"),
    ])
    _trip_adder(hass, entry, async_add_entities, lambda e, t: [TripAlertsSwitch(e, t)])


# --------------------------------------------------------------------------
# number
# --------------------------------------------------------------------------
class TripLeadNumber(TripEntity, NumberEntity):
    _attr_native_min_value = 0
    _attr_native_max_value = 90
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = "min"

    def __init__(self, entry, trip_id):
        super().__init__(entry, trip_id, "lead", "Vorlauf", "mdi:walk")

    @property
    def native_value(self):
        return self.trip.get("lead", 0)

    async def async_set_native_value(self, value: float) -> None:
        self.planner.update_trips(self.trip_id, lead=int(value))


class SettingNumber(PlannerEntity, NumberEntity):
    _attr_mode = NumberMode.BOX
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "min"

    def __init__(self, entry, key, name, icon, lo, hi):
        super().__init__(entry, key, name, icon)
        self._key = key
        self._attr_native_min_value = lo
        self._attr_native_max_value = hi

    @property
    def native_value(self):
        return int(self.planner.settings()[self._key])

    async def async_set_native_value(self, value: float) -> None:
        self.planner.update_settings({self._key: int(value)})


async def setup_number(hass, entry, async_add_entities) -> None:
    async_add_entities([
        SettingNumber(entry, "default_lead", "Standard-Vorlauf", "mdi:walk", 0, 90),
        SettingNumber(entry, "leave_soon", "Bald-losgehen-Erinnerung", "mdi:timer-sand", 0, 60),
        SettingNumber(entry, "delay_threshold", "Verspätungsalarm ab", "mdi:clock-alert-outline", 1, 60),
        SettingNumber(entry, "check_interval", "Prüfintervall", "mdi:refresh", 1, 30),
        SettingNumber(entry, "window", "Überwachung ab", "mdi:eye-outline", 15, 240),
    ])
    _trip_adder(hass, entry, async_add_entities, lambda e, t: [TripLeadNumber(e, t)])


# --------------------------------------------------------------------------
# text
# --------------------------------------------------------------------------
class PlaceText(PlannerEntity, TextEntity):
    _attr_native_max = 255

    def __init__(self, entry, key, name, icon):
        super().__init__(entry, key, name, icon)
        self._key = key

    @property
    def native_value(self):
        return self.planner.inputs[self._key] or ""

    async def async_set_value(self, value: str) -> None:
        self.planner.set_input(self._key, value)


async def setup_text(hass, entry, async_add_entities) -> None:
    async_add_entities([
        PlaceText(entry, "from", "Start", "mdi:map-marker"),
        PlaceText(entry, "to", "Ziel", "mdi:flag-checkered"),
    ])


# --------------------------------------------------------------------------
# select (pick a zone / person / current location into Start or Ziel)
# --------------------------------------------------------------------------
class PlacePick(PlannerEntity, SelectEntity):
    def __init__(self, entry, key, name):
        super().__init__(entry, f"pick_{key}", name, "mdi:map-marker-radius")
        self._key = key

    @property
    def options(self):
        return [NONE_OPTION] + self.planner.place_choices()

    @property
    def current_option(self):
        return NONE_OPTION

    async def async_select_option(self, option: str) -> None:
        if option != NONE_OPTION:
            self.planner.set_input(self._key, option)
        self.async_write_ha_state()


async def setup_select(hass, entry, async_add_entities) -> None:
    async_add_entities([
        PlacePick(entry, "from", "Start wählen"),
        PlacePick(entry, "to", "Ziel wählen"),
    ])


# --------------------------------------------------------------------------
# datetime
# --------------------------------------------------------------------------
class SearchTime(PlannerEntity, DateTimeEntity):
    def __init__(self, entry):
        super().__init__(entry, "time", "Reisezeit", "mdi:clock-outline")

    @property
    def native_value(self):
        value = self.planner.inputs["time"] or dt_util.now().replace(second=0, microsecond=0)
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt_util.get_default_time_zone())
        return value

    async def async_set_value(self, value: datetime) -> None:
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt_util.get_default_time_zone())
        self.planner.set_input("time", value)


async def setup_datetime(hass, entry, async_add_entities) -> None:
    async_add_entities([SearchTime(entry)])


# --------------------------------------------------------------------------
# buttons
# --------------------------------------------------------------------------
class PlannerButton(PlannerEntity, ButtonEntity):
    def __init__(self, entry, key, name, icon):
        super().__init__(entry, key, name, icon)
        self._key = key

    async def async_press(self) -> None:
        planner = self.planner
        if self._key == "search":
            await planner.async_search()
        elif self._key == "now":
            planner.set_input("time", dt_util.now().replace(second=0, microsecond=0))
        elif self._key == "swap":
            a, b = planner.inputs["from"], planner.inputs["to"]
            planner.inputs["from"] = b
            planner.set_input("to", a)


async def setup_button(hass, entry, async_add_entities) -> None:
    async_add_entities([
        PlannerButton(entry, "search", "Suchen", "mdi:magnify"),
        PlannerButton(entry, "now", "Jetzt", "mdi:clock-fast"),
        PlannerButton(entry, "swap", "Tauschen", "mdi:swap-vertical"),
    ])
