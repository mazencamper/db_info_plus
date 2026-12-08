"""DB Info Plus – journey planner for Home Assistant (fork of DB Info).

The setup code lives in integration.py; this file only re-exports it.
"""
from .integration import (  # noqa: F401
    CONFIG_SCHEMA,
    PLANNER_PLATFORMS,
    PLATFORMS,
    async_reload_entry,
    async_setup,
    async_setup_entry,
    async_unload_entry,
)
