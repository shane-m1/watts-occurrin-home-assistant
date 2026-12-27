"""Constants for the Watts Occurrin’ integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "watts_occurrin"
NAME: Final = "Watts Occurrin’"

DEFAULT_API_URL: Final = "https://api.watts-occurr.in/api/v1"
# The address people type the connection code from (My system in the app).
APP_URL: Final = "https://watts-occurr.in"

# Config entry data.
CONF_API_URL: Final = "api_url"
CONF_SESSION_TOKEN: Final = "session_token"
CONF_OWNER_ID: Final = "owner_id"
CONF_CODE: Final = "code"

# Config entry options: the Home Assistant sensors to read.
CONF_SOLAR: Final = "solar"
CONF_HOME: Final = "home"
CONF_GRID_IMPORT: Final = "grid_import"
CONF_GRID_EXPORT: Final = "grid_export"
CONF_GRID_NET: Final = "grid_net"
CONF_GRID_NET_EXPORT_POSITIVE: Final = "grid_net_export_positive"
CONF_BATTERY_CHARGE: Final = "battery_charge"
CONF_BATTERY_DISCHARGE: Final = "battery_discharge"
CONF_BATTERY_NET: Final = "battery_net"
CONF_BATTERY_NET_CHARGE_POSITIVE: Final = "battery_net_charge_positive"
CONF_BATTERY_SOC: Final = "battery_soc"

# Optional power sensors for each string of panels, in the order the app names them (PV1, PV2...).
PV_OPTIONS: Final = tuple(f"pv{n}" for n in range(1, 9))

ENTITY_OPTIONS: Final = (
    CONF_SOLAR,
    CONF_HOME,
    CONF_GRID_IMPORT,
    CONF_GRID_EXPORT,
    CONF_GRID_NET,
    CONF_BATTERY_CHARGE,
    CONF_BATTERY_DISCHARGE,
    CONF_BATTERY_NET,
    CONF_BATTERY_SOC,
    *PV_OPTIONS,
)

# Optional kWh sensors for each day's energy. An empty one uses the Energy dashboard's.
CONF_KWH_SOLAR: Final = "solar_kwh"
CONF_KWH_GRID_IMPORT: Final = "grid_import_kwh"
CONF_KWH_GRID_EXPORT: Final = "grid_export_kwh"
CONF_KWH_BATTERY_CHARGE: Final = "battery_charge_kwh"
CONF_KWH_BATTERY_DISCHARGE: Final = "battery_discharge_kwh"
CONF_KWH_HOME: Final = "home_kwh"

ENERGY_OPTIONS: Final = (
    CONF_KWH_SOLAR,
    CONF_KWH_GRID_IMPORT,
    CONF_KWH_GRID_EXPORT,
    CONF_KWH_BATTERY_CHARGE,
    CONF_KWH_BATTERY_DISCHARGE,
    CONF_KWH_HOME,
)

# Optional details of the system itself, sent once a day (details.py).
CONF_EXPORT_LIMIT: Final = "export_limit"
CONF_BATTERY_SIZE: Final = "battery_size"
CONF_BATTERY_MAX_POWER: Final = "battery_max_power"
CONF_INVERTER_RATING: Final = "inverter_rating"
CONF_INVERTER_MAKE: Final = "inverter_make"
CONF_INVERTER_MODEL: Final = "inverter_model"

DETAIL_OPTIONS: Final = (
    CONF_EXPORT_LIMIT,
    CONF_BATTERY_SIZE,
    CONF_BATTERY_MAX_POWER,
    CONF_INVERTER_RATING,
    CONF_INVERTER_MAKE,
    CONF_INVERTER_MODEL,
)

# The connector API links one inverter per account. Every Home Assistant install uses
# the same serial, so reinstalling Home Assistant re-links without a conflict.
VENDOR: Final = "homeassistant"
SERIAL: Final = "home-assistant"

# Watts Occurrin’ accepts one push per account every five minutes (https://watts-occurr.in/docs/connector-api.md).
PUSH_INTERVAL: Final = timedelta(minutes=5)
# Seconds after each five-minute boundary to push, so that minute's reading is in the batch.
PUSH_OFFSET_SECONDS: Final = 10
MAX_BATCH_SAMPLES: Final = 500
# Readings older than this are ignored by the API, so they are not kept.
RETENTION: Final = timedelta(days=30)
