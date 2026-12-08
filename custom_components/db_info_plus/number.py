"""Number entities (journey planner only)."""

from __future__ import annotations

from .planner_entities import setup_number


async def async_setup_entry(hass, entry, async_add_entities):
    await setup_number(hass, entry, async_add_entities)
