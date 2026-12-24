"""What is known about the system itself: export limit, battery size and the inverter.

Sent once a day beside the readings, so the owner doesn't have to type it into the app.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant

from .const import (
    CONF_BATTERY_MAX_POWER,
    CONF_BATTERY_SIZE,
    CONF_EXPORT_LIMIT,
    CONF_INVERTER_MAKE,
    CONF_INVERTER_MODEL,
    CONF_INVERTER_RATING,
)
from .samples import ENERGY_UNITS, POWER_UNITS, to_float

# What the API takes: (least, most), in kW or kWh.
_LIMITS = {
    CONF_EXPORT_LIMIT: (0.0, 1000.0),
    CONF_BATTERY_SIZE: (0.1, 1000.0),
    CONF_BATTERY_MAX_POWER: (0.1, 1000.0),
    CONF_INVERTER_RATING: (0.5, 1000.0),
}
_UNITS = {**POWER_UNITS, **ENERGY_UNITS}
# The API refuses these in a name.
_NOT_TEXT = re.compile(r"[\x00-\x1f\x7f<>]")
MAX_TEXT = 60


def read_value(hass: HomeAssistant, option: str, entity_id: str) -> tuple[float | None, bool]:
    """One detail in kW or kWh, or None when there is nothing to say, and whether its sensor is working."""
    state = hass.states.get(entity_id)
    number = to_float(state.state) if state else None
    if state is None or number is None:
        return None, False
    # An export limit set as high as it goes is how inverters say there is none.
    highest = state.attributes.get("max")
    if option == CONF_EXPORT_LIMIT and isinstance(highest, (int, float)) and number >= highest:
        return None, True
    factor = _UNITS.get(state.attributes.get("unit_of_measurement") or "")
    if factor is None:
        return None, True
    value = round(number * factor, 2)
    least, most = _LIMITS[option]
    return (value if least <= value <= most else None), True


def _text(value: Any) -> str | None:
    return _NOT_TEXT.sub("", value).strip()[:MAX_TEXT].strip() or None if isinstance(value, str) else None


def read_details(hass: HomeAssistant, options: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """The API's "system", and whether every chosen sensor could be read.

    One that isn't working is left out, so the app keeps its last value. One that isn't chosen, or has nothing to
    say, is sent as null, so the app uses what the owner typed.
    """
    values: dict[str, float | None] = {}
    waiting: set[str] = set()
    for option in _LIMITS:
        values[option] = None
        if entity_id := options.get(option):
            values[option], working = read_value(hass, option, entity_id)
            if not working:
                waiting.add(option)

    system: dict[str, Any] = {}
    if CONF_EXPORT_LIMIT not in waiting:
        system["exportLimitKw"] = values[CONF_EXPORT_LIMIT]
    if not waiting & {CONF_BATTERY_SIZE, CONF_BATTERY_MAX_POWER}:
        size = values[CONF_BATTERY_SIZE]
        system["batteries"] = [{"capacityKwh": size, "maxKw": values[CONF_BATTERY_MAX_POWER]}] if size else None
    if CONF_INVERTER_RATING not in waiting:
        inverter = {
            "manufacturer": _text(options.get(CONF_INVERTER_MAKE)),
            "model": _text(options.get(CONF_INVERTER_MODEL)),
            "ratedAcKw": values[CONF_INVERTER_RATING],
        }
        system["inverter"] = inverter if any(inverter.values()) else None
    return system, not waiting


def describe(system: Mapping[str, Any]) -> str | None:
    """The details in words, for the check page."""
    parts = []
    if (limit := system.get("exportLimitKw")) is not None:
        parts.append(f"export limit {limit:g} kW")
    for battery in system.get("batteries") or []:
        power = f" ({battery['maxKw']:g} kW)" if battery["maxKw"] else ""
        parts.append(f"battery {battery['capacityKwh']:g} kWh{power}")
    if inverter := system.get("inverter"):
        name = " ".join(filter(None, (inverter["manufacturer"], inverter["model"])))
        rating = f"{inverter['ratedAcKw']:g} kW" if inverter["ratedAcKw"] else ""
        parts.append(f"inverter {', '.join(filter(None, (name, rating)))}")
    return ", ".join(parts) or None
