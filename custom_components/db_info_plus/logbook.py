"""Show DB Info Plus alerts in the logbook."""

from __future__ import annotations

from homeassistant.components.logbook import LOGBOOK_ENTRY_ENTITY_ID, LOGBOOK_ENTRY_MESSAGE, LOGBOOK_ENTRY_NAME
from homeassistant.core import Event, HomeAssistant, callback

from .const import DOMAIN, EVENT_ALERT


@callback
def async_describe_events(hass: HomeAssistant, async_describe_event) -> None:
    """Describe the alert event: what was sent, for which trip."""

    @callback
    def async_describe(event: Event) -> dict:
        data = event.data
        message = str(data.get("message") or "").replace("\n", " · ")
        if data.get("alerts") is False:
            message += " (alerts off – not sent)"
        entry = {
            LOGBOOK_ENTRY_NAME: data.get("title") or "DB Info Plus",
            LOGBOOK_ENTRY_MESSAGE: message,
        }
        if data.get("entity_id"):
            entry[LOGBOOK_ENTRY_ENTITY_ID] = data["entity_id"]
        return entry

    async_describe_event(DOMAIN, EVENT_ALERT, async_describe)
