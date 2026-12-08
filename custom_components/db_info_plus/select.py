"""Select entities (journey planner only)."""

from __future__ import annotations

from .planner_entities import setup_select


async def async_setup_entry(hass, entry, async_add_entities):
    await setup_select(hass, entry, async_add_entities)
