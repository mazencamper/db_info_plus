from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DEFAULT_MAX_CONNECTIONS, DOMAIN, SIGNAL_PLANNER
from .entity import build_device_info


async def async_setup_entry(hass, entry, async_add_entities):
    from .const import CONF_ENTRY_TYPE, ENTRY_TYPE_PLANNER

    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PLANNER:
        from .planner_entities import setup_sensor

        await setup_sensor(hass, entry, async_add_entities)
        return
    coordinator = entry.runtime_data
    sensors = []

    for i in range(DEFAULT_MAX_CONNECTIONS):
        sensors.append(DBTrainSensor(coordinator, entry, i))

    # No update_before_add: the coordinator already holds fresh data from
    # async_config_entry_first_refresh, and update_before_add would make
    # every sensor request yet another refresh (= extra API round trips).
    async_add_entities(sensors)


class DBTrainSensor(CoordinatorEntity, Entity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, entry, index):
        super().__init__(coordinator)
        self.entry = entry
        self.index = index
        self._attr_icon = "mdi:train"

        self._attr_device_info = build_device_info(entry)
        self._attr_translation_key = "connection"
        self._attr_translation_placeholders = {"number": str(index + 1)}
        self._attr_unique_id = f"{DOMAIN}_{entry.entry_id}_{index + 1}"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # the bell (pinned or not) follows the journey planner
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_PLANNER, self.async_write_ha_state)
        )

    def _last_update(self):
        # only on connection 1: on every sensor it would make the recorder
        # store all of them again after each fetch
        if self.index != 0:
            return None
        last = getattr(self.coordinator, "last_fetch", None)
        return last.isoformat() if last else None

    def _pinned(self, journey) -> bool:
        from .integration import get_planner

        planner = get_planner(self.hass)
        try:
            return bool(planner and planner.is_pinned(journey))
        except Exception:  # pylint: disable=broad-except
            return False

    def _journey(self):
        data = self.coordinator.data or {}
        return (data.get("journeys") or {}).get(self.index)

    @property
    def state(self):
        journey = self._journey()
        if journey:
            return journey.get("Departure Time Real") or journey.get("Departure Time")
        return None

    @property
    def extra_state_attributes(self):
        journey = self._journey()
        paused = bool(getattr(self.coordinator, "paused", False))
        if not journey:
            attrs = {"paused": paused}
            if self.index == 0:
                attrs["last_update"] = self._last_update()
            return attrs

        attrs = {
            "paused": paused,
            "pinned": self._pinned(journey),
            "Departure": journey.get("Departure"),
            "Arrival": journey.get("Arrival"),
            "Departure Time": journey.get("Departure Time"),
            "Departure Time Real": journey.get("Departure Time Real"),
            "Arrival Time": journey.get("Arrival Time"),
            "Arrival Time Real": journey.get("Arrival Time Real"),
            "Duration": journey.get("Duration"),
            "Name": journey.get("Name"),
            "Transfers": journey.get("Transfers"),
            "Problems": journey.get("Problems"),
            "Details": journey.get("Details"),
            "Source": journey.get("Source"),
        }
        if self.index == 0:
            attrs["last_update"] = self._last_update()
        return attrs