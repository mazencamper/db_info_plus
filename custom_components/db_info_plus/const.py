"""Constants for the db_info integration."""

from zoneinfo import ZoneInfo

DOMAIN = "db_info_plus"

# Configuration keys
CONF_START = "Startpunkt"
CONF_DESTINATION = "Ziel"
CONF_UPDATE_INTERVAL = "Update Intervall"
CONF_CONNECTION_TYPE = "Verkehrsmittel"
CONF_MAX_TRANSFERS = "Max_Umstiege"

# Default values
DEFAULT_UPDATE_INTERVAL = 10
DEFAULT_MAX_CONNECTIONS = 5
# None = unbegrenzt (aktuelles/bisheriges Verhalten)
DEFAULT_MAX_TRANSFERS = None

# Connection types
CONNECTION_ALL = "all"
CONNECTION_REGIONAL = "regional"
CONNECTION_LONG_DISTANCE = "long_distance"
CONNECTION_CUSTOM = "custom"

# Config key for custom transport types
CONF_TRANSPORT_TYPES = "Verkehrsmittel_Custom"

# All available transport types (DB API values)
ALL_TRANSPORT_TYPES = [
    "SBAHN", "UBAHN", "TRAM", "BUS", "SCHIFF", "AST/RUFBUS", "ICE", "IC/EC", "NAHVERKEHR", "SONSTIGE"
]

# Default selection of the custom transport type step
TRANSPORT_TYPES_ALL = ALL_TRANSPORT_TYPES

# Entity suffixes
DATETIME_ENTITY_SUFFIX = "_departure_time"
USE_CUSTOM_TIME_SUFFIX = "_custom_time"
USE_ARRIVAL_TIME_SUFFIX = "_use_arrival_time"

# All trip-planning backends are German and interpret request times without
# an explicit UTC offset as German local time. Request times are therefore
# always built in this zone, and offset-less times in responses are
# interpreted in it - independent of the TZ of the Home Assistant process.
API_TIME_ZONE = ZoneInfo("Europe/Berlin")

# ---------------------------------------------------------------------------
# DB Info Plus: journey planner
# ---------------------------------------------------------------------------
CONF_ENTRY_TYPE = "entry_type"
ENTRY_TYPE_ROUTE = "route"
ENTRY_TYPE_PLANNER = "planner"

CONF_NOTIFY = "notify_service"
CONF_VOICE = "voice_script"
CONF_ME = "me"
CONF_LEAVE_SOON = "leave_soon"
CONF_DELAY_THRESHOLD = "delay_threshold"
CONF_CHECK_INTERVAL = "check_interval"
CONF_WINDOW = "window"
CONF_DEFAULT_LEAD = "default_lead"

CONF_LANGUAGE = "language"
CONF_PUSH_ON = "push_on"
CONF_VOICE_ON = "voice_on"
CONF_VOICE_MODE = "voice_mode"
CONF_TTS_ENTITY = "tts_entity"
CONF_TTS_TARGETS = "tts_targets"
CONF_TTS_VOICE = "tts_voice"

DEFAULT_LEAVE_SOON = 5
DEFAULT_DELAY_THRESHOLD = 1
DEFAULT_CHECK_INTERVAL = 2
DEFAULT_WINDOW = 90
DEFAULT_DEFAULT_LEAD = 5

CURRENT_LOCATION = "📍 Aktueller Standort"

EVENT_ALERT = f"{DOMAIN}_alert"
SIGNAL_PLANNER = f"{DOMAIN}_planner_updated"
SIGNAL_TRIP_ADDED = f"{DOMAIN}_trip_added"
SIGNAL_TRIP_REMOVED = f"{DOMAIN}_trip_removed"
SIGNAL_TRIP_UPDATED = f"{DOMAIN}_trip_updated"
SIGNAL_CONTROL = f"{DOMAIN}_control_changed"

# Everything the settings card / set_settings service may change, with defaults
SETTINGS_DEFAULTS = {
    CONF_PUSH_ON: True,
    CONF_NOTIFY: "",
    CONF_VOICE_ON: True,
    CONF_VOICE_MODE: "script",
    CONF_VOICE: "",
    CONF_TTS_ENTITY: "",
    CONF_TTS_TARGETS: [],
    CONF_TTS_VOICE: "",
    CONF_LANGUAGE: "",
    CONF_ME: "",
    CONF_DEFAULT_LEAD: DEFAULT_DEFAULT_LEAD,
    CONF_LEAVE_SOON: DEFAULT_LEAVE_SOON,
    CONF_DELAY_THRESHOLD: DEFAULT_DELAY_THRESHOLD,
    CONF_CHECK_INTERVAL: DEFAULT_CHECK_INTERVAL,
    CONF_WINDOW: DEFAULT_WINDOW,
}
