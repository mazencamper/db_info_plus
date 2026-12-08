"""Text entities (journey planner only)."""

from __future__ import annotations

from .planner_entities import setup_text


async def async_setup_entry(hass, entry, async_add_entities):
    await setup_text(hass, entry, async_add_entities)
