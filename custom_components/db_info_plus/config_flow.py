import logging

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntityFilterSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    TextSelector,
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .bahn_api import TripSourcesUnavailable, get_trip_info
from .const import (
    CONF_CONNECTION_TYPE,
    CONF_DESTINATION,
    CONF_MAX_TRANSFERS,
    CONF_START,
    CONF_TRANSPORT_TYPES,
    CONF_UPDATE_INTERVAL,
    CONNECTION_ALL,
    CONNECTION_CUSTOM,
    CONNECTION_LONG_DISTANCE,
    CONNECTION_REGIONAL,
    DOMAIN,
    TRANSPORT_TYPES_ALL,
    CONF_ENTRY_TYPE,
    ENTRY_TYPE_PLANNER,
    CONF_NOTIFY,
    CONF_VOICE,
    CONF_ME,
    CONF_LEAVE_SOON,
    CONF_DELAY_THRESHOLD,
    CONF_CHECK_INTERVAL,
    CONF_WINDOW,
    CONF_DEFAULT_LEAD,
    DEFAULT_LEAVE_SOON,
    DEFAULT_DELAY_THRESHOLD,
    DEFAULT_CHECK_INTERVAL,
    DEFAULT_WINDOW,
    DEFAULT_DEFAULT_LEAD,
    CONF_PUSH_ON,
    CONF_VOICE_ON,
    CONF_VOICE_MODE,
    CONF_TTS_ENTITY,
    CONF_TTS_TARGETS,
    CONF_TTS_VOICE,
    CONF_LANGUAGE,
)
from .sessions import async_get_dbnav_session

_LOGGER = logging.getLogger(__name__)

# Human-readable labels for individual transport types
TRANSPORT_TYPE_LABELS = {
    "SBAHN": "S-Bahn",
    "UBAHN": "U-Bahn",
    "TRAM": "Tram",
    "BUS": "Bus",
    "SCHIFF": "Schiff",
    "AST/RUFBUS": "AST/Rufbus",
    "ICE": "ICE",
    "IC/EC": "IC/EC",
    "NAHVERKEHR": "Nahverkehr",
    "SONSTIGE": "Sonstige"
}

CONNECTION_TYPE_OPTIONS = [
    {"value": CONNECTION_ALL, "label": "Alle Verkehrsmittel"},
    {"value": CONNECTION_REGIONAL, "label": "Nur Nahverkehr"},
    {"value": CONNECTION_LONG_DISTANCE, "label": "Nur Fernverkehr"},
    {"value": CONNECTION_CUSTOM, "label": "Benutzerdefiniert \u2026"},
]

# Sentinel used for the "no restriction" choice in the max-transfers dropdown.
# NOTE: deliberately NOT implemented as an empty/optional NumberSelector.
# HA's frontend form renderer initializes unset optional NumberSelector
# fields to 0 rather than leaving them empty, so an "empty = unlimited"
# design silently saves 0 (= direct connections only) whenever the options
# form is submitted without the user touching the field. A SelectSelector
# with an explicit default avoids that ambiguity entirely.
MAX_TRANSFERS_UNLIMITED = "unbegrenzt"

# Labels come from translations/<lang>.json ("selector" -> "max_transfers").
MAX_TRANSFERS_OPTIONS = [MAX_TRANSFERS_UNLIMITED] + [str(i) for i in range(10)]


def _max_transfers_to_option(max_transfers):
    """Convert the stored value (None or int) to a dropdown option string."""
    if max_transfers is None:
        return MAX_TRANSFERS_UNLIMITED
    return str(max_transfers)


def _option_to_max_transfers(option):
    """Convert a submitted dropdown option string back to None or int."""
    if option is None or option == MAX_TRANSFERS_UNLIMITED:
        return None
    return int(option)


TRANSPORT_TYPE_OPTIONS = [
    {"value": k, "label": v} for k, v in TRANSPORT_TYPE_LABELS.items()
]


def _build_main_schema(valid_inputs):
    return vol.Schema(
        {
            vol.Required(CONF_START): EntitySelector(
                EntityFilterSelectorConfig(include_entities=valid_inputs)
            ),
            vol.Required(CONF_DESTINATION): EntitySelector(
                EntityFilterSelectorConfig(include_entities=valid_inputs)
            ),
            vol.Required(
                CONF_CONNECTION_TYPE, default=CONNECTION_ALL
            ): SelectSelector(
                SelectSelectorConfig(
                    options=CONNECTION_TYPE_OPTIONS,
                    mode="dropdown",
                    translation_key="connection_type",
                )
            ),
            vol.Optional(CONF_UPDATE_INTERVAL, default=10): NumberSelector(
                NumberSelectorConfig(min=1, max=60, mode=NumberSelectorMode.BOX)
            ),
            vol.Optional(
                CONF_MAX_TRANSFERS, default=MAX_TRANSFERS_UNLIMITED
            ): SelectSelector(
                SelectSelectorConfig(
                    options=MAX_TRANSFERS_OPTIONS,
                    mode="dropdown",
                    translation_key="max_transfers",
                )
            ),
        }
    )


def _build_custom_schema(current_types=None):
    return vol.Schema(
        {
            vol.Required(
                CONF_TRANSPORT_TYPES,
                default=current_types or TRANSPORT_TYPES_ALL,
            ): SelectSelector(
                SelectSelectorConfig(
                    options=TRANSPORT_TYPE_OPTIONS,
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                )
            ),
        }
    )


def _build_options_schema(current_connection_type, current_interval, current_max_transfers=None):
    return vol.Schema(
        {
            vol.Required(
                CONF_CONNECTION_TYPE, default=current_connection_type
            ): SelectSelector(
                SelectSelectorConfig(
                    options=CONNECTION_TYPE_OPTIONS,
                    mode="dropdown",
                    translation_key="connection_type",
                )
            ),
            vol.Required(
                CONF_UPDATE_INTERVAL, default=current_interval
            ): NumberSelector(
                NumberSelectorConfig(min=1, max=60, mode=NumberSelectorMode.BOX)
            ),
            vol.Optional(
                CONF_MAX_TRANSFERS,
                default=_max_transfers_to_option(current_max_transfers),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=MAX_TRANSFERS_OPTIONS,
                    mode="dropdown",
                    translation_key="max_transfers",
                )
            ),
        }
    )


def _planner_schema(cur: dict):
    def num(key, default, lo, hi):
        return vol.Required(key, default=cur.get(key, default)), NumberSelector(
            NumberSelectorConfig(min=lo, max=hi, step=1, mode=NumberSelectorMode.BOX)
        )

    def opt(key, selector):
        return vol.Optional(key, description={"suggested_value": cur.get(key)}), selector

    fields = {}
    fields[vol.Required(CONF_PUSH_ON, default=cur.get(CONF_PUSH_ON, True))] = BooleanSelector()
    k, v = opt(CONF_NOTIFY, TextSelector()); fields[k] = v
    fields[vol.Required(CONF_VOICE_ON, default=cur.get(CONF_VOICE_ON, True))] = BooleanSelector()
    fields[vol.Required(CONF_VOICE_MODE, default=cur.get(CONF_VOICE_MODE, "script"))] = SelectSelector(
        SelectSelectorConfig(options=["script", "tts"], mode="list", translation_key="voice_mode")
    )
    k, v = opt(CONF_VOICE, EntitySelector(EntitySelectorConfig(domain="script"))); fields[k] = v
    k, v = opt(CONF_TTS_ENTITY, EntitySelector(EntitySelectorConfig(domain="tts"))); fields[k] = v
    k, v = opt(CONF_TTS_TARGETS, EntitySelector(EntitySelectorConfig(domain="media_player", multiple=True))); fields[k] = v
    k, v = opt(CONF_TTS_VOICE, TextSelector()); fields[k] = v
    fields[vol.Required(CONF_LANGUAGE, default=cur.get(CONF_LANGUAGE) or "auto")] = SelectSelector(
        SelectSelectorConfig(options=["auto", "de", "en"], mode="dropdown", translation_key="language")
    )
    k, v = opt(CONF_ME, EntitySelector(EntitySelectorConfig(domain=["person", "device_tracker"]))); fields[k] = v
    for key, default, lo, hi in (
        (CONF_DEFAULT_LEAD, DEFAULT_DEFAULT_LEAD, 0, 90),
        (CONF_LEAVE_SOON, DEFAULT_LEAVE_SOON, 0, 60),
        (CONF_DELAY_THRESHOLD, DEFAULT_DELAY_THRESHOLD, 1, 60),
        (CONF_CHECK_INTERVAL, DEFAULT_CHECK_INTERVAL, 1, 30),
        (CONF_WINDOW, DEFAULT_WINDOW, 15, 240),
    ):
        k, v = num(key, default, lo, hi)
        fields[k] = v
    return vol.Schema(fields)


def _clean_planner_input(user_input: dict) -> dict:
    out = {}
    for key, value in user_input.items():
        if key == CONF_LANGUAGE and value == "auto":
            value = ""
        if value is None:
            continue
        out[key] = int(value) if isinstance(value, float) else value
    return out


class DBInfoConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self._data = {}

    async def _test_connection(
        self, start_entity_id, destination_entity_id, connection_type,
        transport_types=None, max_transfers=None,
    ):
        """Try a real trip request to make sure at least one backend is reachable.

        Returns True if at least one source returned usable journeys,
        False otherwise (including if the entities have no coordinates
        yet, e.g. a person who hasn't reported a location).
        """
        start_state = self.hass.states.get(start_entity_id)
        dest_state = self.hass.states.get(destination_entity_id)
        if start_state is None or dest_state is None:
            return False

        start_attrs = start_state.attributes
        dest_attrs = dest_state.attributes
        if "latitude" not in start_attrs or "longitude" not in start_attrs:
            return False
        if "latitude" not in dest_attrs or "longitude" not in dest_attrs:
            return False

        start_coords = (start_attrs["latitude"], start_attrs["longitude"])
        dest_coords = (dest_attrs["latitude"], dest_attrs["longitude"])

        try:
            result = await get_trip_info(
                start_coords,
                dest_coords,
                connection_type=connection_type,
                transport_types=transport_types,
                max_transfers=max_transfers,
                http_session=async_get_clientsession(self.hass),
                dbnav_session=async_get_dbnav_session(self.hass),
            )
        except TripSourcesUnavailable as err:
            _LOGGER.warning("Connection test failed: %s", err)
            return False
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("Error testing connection during config flow")
            return False

        return bool(result.get("journeys"))

    async def async_step_user(self, user_input=None):
        has_planner = any(
            e.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PLANNER for e in self._async_current_entries()
        )
        if not has_planner:
            return self.async_show_menu(step_id="user", menu_options=["planner", "route"])
        return await self.async_step_route()

    async def async_step_planner(self, user_input=None):
        await self.async_set_unique_id(ENTRY_TYPE_PLANNER)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(
                title="Fahrtplaner",
                data={CONF_ENTRY_TYPE: ENTRY_TYPE_PLANNER},
                options=_clean_planner_input(user_input),
            )
        return self.async_show_form(step_id="planner", data_schema=_planner_schema({}))

    async def async_step_route(self, user_input=None):
        errors = {}

        all_persons = self.hass.states.async_all("person")
        valid_persons = [
            p.entity_id
            for p in all_persons
            if "latitude" in p.attributes and "longitude" in p.attributes
        ]
        valid_inputs = valid_persons + [
            z.entity_id for z in self.hass.states.async_all("zone")
        ]

        if not valid_inputs:
            errors["base"] = "no_entities_with_coordinates"

        if user_input is not None and not errors:
            await self.async_set_unique_id(
                f"{user_input[CONF_START]}::{user_input[CONF_DESTINATION]}"
            )
            self._abort_if_unique_id_configured()

            self._data = user_input

            if user_input.get(CONF_CONNECTION_TYPE) == CONNECTION_CUSTOM:
                return await self.async_step_custom_types()

            max_transfers = _option_to_max_transfers(user_input.get(CONF_MAX_TRANSFERS))

            connected = await self._test_connection(
                user_input[CONF_START],
                user_input[CONF_DESTINATION],
                user_input[CONF_CONNECTION_TYPE],
                max_transfers=max_transfers,
            )
            if not connected:
                errors["base"] = "cannot_connect"
            else:
                start_state = self.hass.states.get(user_input[CONF_START])
                dest_state = self.hass.states.get(user_input[CONF_DESTINATION])
                start_name = start_state.name if start_state else user_input[CONF_START]
                dest_name = dest_state.name if dest_state else user_input[CONF_DESTINATION]

                return self.async_create_entry(
                    title=f"{start_name} -> {dest_name}",
                    data={
                        CONF_START: user_input[CONF_START],
                        CONF_DESTINATION: user_input[CONF_DESTINATION],
                        CONF_CONNECTION_TYPE: user_input[CONF_CONNECTION_TYPE],
                    },
                    options={
                        CONF_UPDATE_INTERVAL: user_input.get(CONF_UPDATE_INTERVAL, 10),
                        CONF_MAX_TRANSFERS: max_transfers,
                    },
                )

        return self.async_show_form(
            step_id="route",
            data_schema=_build_main_schema(valid_inputs),
            errors=errors,
        )

    async def async_step_custom_types(self, user_input=None):
        errors = {}

        if user_input is not None:
            max_transfers = _option_to_max_transfers(self._data.get(CONF_MAX_TRANSFERS))

            connected = await self._test_connection(
                self._data[CONF_START],
                self._data[CONF_DESTINATION],
                CONNECTION_CUSTOM,
                transport_types=user_input[CONF_TRANSPORT_TYPES],
                max_transfers=max_transfers,
            )
            if not connected:
                errors["base"] = "cannot_connect"
            else:
                start_state = self.hass.states.get(self._data[CONF_START])
                dest_state = self.hass.states.get(self._data[CONF_DESTINATION])
                start_name = start_state.name if start_state else self._data[CONF_START]
                dest_name = dest_state.name if dest_state else self._data[CONF_DESTINATION]

                return self.async_create_entry(
                    title=f"{start_name} -> {dest_name}",
                    data={
                        CONF_START: self._data[CONF_START],
                        CONF_DESTINATION: self._data[CONF_DESTINATION],
                        CONF_CONNECTION_TYPE: CONNECTION_CUSTOM,
                        CONF_TRANSPORT_TYPES: user_input[CONF_TRANSPORT_TYPES],
                    },
                    options={
                        CONF_UPDATE_INTERVAL: self._data.get(CONF_UPDATE_INTERVAL, 10),
                        CONF_MAX_TRANSFERS: max_transfers,
                    },
                )

        return self.async_show_form(
            step_id="custom_types",
            data_schema=_build_custom_schema(),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input=None):
        """Change start / destination of a route without deleting it."""
        entry = self._get_reconfigure_entry()
        if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PLANNER:
            return self.async_abort(reason="reconfigure_not_supported")

        valid_inputs = [
            p.entity_id for p in self.hass.states.async_all("person")
            if "latitude" in p.attributes and "longitude" in p.attributes
        ] + [z.entity_id for z in self.hass.states.async_all("zone")]
        errors = {}
        if user_input is not None:
            start, dest = user_input[CONF_START], user_input[CONF_DESTINATION]
            unique_id = f"{start}::{dest}"
            other = next(
                (e for e in self._async_current_entries() if e.unique_id == unique_id and e.entry_id != entry.entry_id),
                None,
            )
            if other is not None:
                errors["base"] = "already_configured"
            elif not await self._test_connection(
                start, dest, entry.data.get(CONF_CONNECTION_TYPE, CONNECTION_ALL),
                transport_types=entry.data.get(CONF_TRANSPORT_TYPES),
                max_transfers=entry.options.get(CONF_MAX_TRANSFERS),
            ):
                errors["base"] = "cannot_connect"
            else:
                start_state = self.hass.states.get(start)
                dest_state = self.hass.states.get(dest)
                title = f"{start_state.name if start_state else start} -> {dest_state.name if dest_state else dest}"
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=unique_id,
                    title=title,
                    data_updates={CONF_START: start, CONF_DESTINATION: dest},
                )

        schema = vol.Schema({
            vol.Required(CONF_START, default=entry.data.get(CONF_START)): EntitySelector(
                EntityFilterSelectorConfig(include_entities=valid_inputs)
            ),
            vol.Required(CONF_DESTINATION, default=entry.data.get(CONF_DESTINATION)): EntitySelector(
                EntityFilterSelectorConfig(include_entities=valid_inputs)
            ),
        })
        return self.async_show_form(step_id="reconfigure", data_schema=schema, errors=errors)

    @staticmethod
    def async_get_options_flow(config_entry):
        return DBInfoOptionsFlowHandler()


class DBInfoOptionsFlowHandler(config_entries.OptionsFlow):
    def __init__(self):
        self._options = {}

    async def async_step_init(self, user_input=None):
        if self.config_entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PLANNER:
            return await self.async_step_planner(user_input)
        return await self.async_step_route(user_input)

    async def async_step_planner(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data=_clean_planner_input(user_input))
        return self.async_show_form(
            step_id="planner", data_schema=_planner_schema(dict(self.config_entry.options))
        )

    async def async_step_route(self, user_input=None):
        current_interval = self.config_entry.options.get(
            CONF_UPDATE_INTERVAL,
            self.config_entry.data.get(CONF_UPDATE_INTERVAL, 10),
        )
        current_connection_type = self.config_entry.options.get(
            CONF_CONNECTION_TYPE,
            self.config_entry.data.get(CONF_CONNECTION_TYPE, CONNECTION_ALL),
        )
        current_max_transfers = self.config_entry.options.get(
            CONF_MAX_TRANSFERS,
            self.config_entry.data.get(CONF_MAX_TRANSFERS, None),
        )

        if user_input is not None:
            self._options = dict(user_input)
            self._options[CONF_MAX_TRANSFERS] = _option_to_max_transfers(
                user_input.get(CONF_MAX_TRANSFERS)
            )

            if user_input.get(CONF_CONNECTION_TYPE) == CONNECTION_CUSTOM:
                return await self.async_step_custom_types()

            return self.async_create_entry(title="", data=self._options)

        return self.async_show_form(
            step_id="init",
            data_schema=_build_options_schema(
                current_connection_type, current_interval, current_max_transfers
            ),
        )

    async def async_step_custom_types(self, user_input=None):
        current_types = self.config_entry.options.get(
            CONF_TRANSPORT_TYPES,
            self.config_entry.data.get(CONF_TRANSPORT_TYPES, TRANSPORT_TYPES_ALL),
        )

        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    **self._options,
                    CONF_TRANSPORT_TYPES: user_input[CONF_TRANSPORT_TYPES],
                },
            )

        return self.async_show_form(
            step_id="custom_types",
            data_schema=_build_custom_schema(current_types),
        )
