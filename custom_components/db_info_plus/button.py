from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .entity import build_device_info


async def async_setup_entry(hass, entry, async_add_entities):
    from .const import CONF_ENTRY_TYPE, ENTRY_TYPE_PLANNER

    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PLANNER:
        from .planner_entities import setup_button

        await setup_button(hass, entry, async_add_entities)
        return
    coordinator = entry.runtime_data
    async_add_entities([DBRefreshButton(coordinator, entry)])


class DBRefreshButton(CoordinatorEntity, ButtonEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = build_device_info(entry)
        self._attr_translation_key = "refresh"
        self._attr_unique_id = f"refresh_{entry.entry_id}"

    @property
    def available(self) -> bool:
        # Always pressable: after a failed update is exactly when a manual
        # retry is wanted (CoordinatorEntity would report unavailable then).
        return True

    async def async_press(self) -> None:
        await self.coordinator.async_manual_refresh()
