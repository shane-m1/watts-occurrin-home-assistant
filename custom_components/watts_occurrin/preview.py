"""What the chosen sensors say right now, in words, to check before saving."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CONF_BATTERY_CHARGE,
    CONF_BATTERY_DISCHARGE,
    CONF_BATTERY_NET,
    CONF_BATTERY_SOC,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_GRID_NET,
    CONF_HOME,
    CONF_SOLAR,
    PV_OPTIONS,
)
from .details import describe, read_details
from .meter import Meter
from .samples import Reader, is_energy_unit

# Less than this is a sensor's noise, not a direction.
IDLE_KW = 0.02

_TODAY = (
    ("generationKwh", "solar"),
    ("gridImportKwh", "imported"),
    ("exportKwh", "exported"),
    ("batteryChargeKwh", "charged"),
    ("batteryDischargeKwh", "discharged"),
    ("homeLoadKwh", "home use"),
)


def _flow(row: Mapping[str, float], first: tuple[str, str], second: tuple[str, str], idle: str) -> str | None:
    """Which way a grid or battery is going, and how much."""
    going = [f"{word} {row[metric]:.2f} kW" for word, metric in (first, second) if row.get(metric, 0) >= IDLE_KW]
    if going:
        return " and ".join(going)
    return idle if first[1] in row or second[1] in row else None


async def async_preview(hass: HomeAssistant, options: Mapping[str, Any]) -> str:
    """One line each for solar, grid, battery and home, and today's kWh so far, as they would be shared."""

    def get(entity_id: str) -> tuple[str, str | None] | None:
        state = hass.states.get(entity_id)
        return (state.state, state.attributes.get("unit_of_measurement")) if state else None

    def missing(*keys: str) -> str:
        if any((state := get(options[key])) and is_energy_unit(state[1]) for key in keys if options.get(key)):
            return "worked out from a kWh counter, so it shows a few minutes after you save"
        return "**no reading right now**"

    row = Reader(options).read(get, dt_util.utcnow())
    solar = row.get("generationKw")
    lines = [f"**Solar**: {f'{solar:.2f} kW' if solar is not None else missing(CONF_SOLAR)}"]
    if chosen := [key for key in PV_OPTIONS if options.get(key)]:
        strings = ", ".join(
            f"{key.upper()} {f'{kw:.2f} kW' if (kw := row.get(f'{key}Kw')) is not None else missing(key)}"
            for key in chosen
        )
        lines.append(f"**Strings**: {strings}")
    grid = (CONF_GRID_NET, CONF_GRID_IMPORT, CONF_GRID_EXPORT)
    if any(options.get(key) for key in grid):
        flow = _flow(row, ("importing", "gridImportKw"), ("exporting", "exportKw"), "0 kW")
        lines.append(f"**Grid**: {flow or missing(*grid)}")
    battery = (CONF_BATTERY_NET, CONF_BATTERY_CHARGE, CONF_BATTERY_DISCHARGE)
    if any(options.get(key) for key in battery):
        flow = _flow(row, ("charging", "batteryChargeKw"), ("discharging", "batteryDischargeKw"), "idle")
        lines.append(f"**Battery**: {flow or missing(*battery)}")
    if options.get(CONF_BATTERY_SOC):
        level = row.get("batteryPercent")
        lines.append(f"**Battery level**: {f'{level:.0f}%' if level is not None else missing()}")
    if options.get(CONF_HOME) or "homeLoadKw" in row:
        home = row.get("homeLoadKw")
        worked_out = "" if options.get(CONF_HOME) else " (worked out from the others)"
        lines.append(f"**Home**: {f'{home:.2f} kW{worked_out}' if home is not None else missing(CONF_HOME)}")
    today = next(iter(await Meter(hass, options).async_read(past=False)), {})
    if kwh := ", ".join(f"{today[key]:.1f} kWh {word}" for key, word in _TODAY if key in today):
        lines.append(f"**Today so far**: {kwh}")
    if details := describe(read_details(hass, options)[0]):
        lines.append(f"**Your system**: {details}")
    return "\n".join(f"- {line}" for line in lines)
