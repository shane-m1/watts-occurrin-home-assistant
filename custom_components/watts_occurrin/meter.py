"""Each day's energy by Home Assistant's own meters (kWh sensors), from the recorder's statistics.

Every kWh in Watts Occurrin’ should be what the system's meter counted, not power readings added up.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CONF_BATTERY_CHARGE,
    CONF_BATTERY_DISCHARGE,
    CONF_BATTERY_NET,
    CONF_KWH_BATTERY_CHARGE,
    CONF_KWH_BATTERY_DISCHARGE,
    CONF_KWH_GRID_EXPORT,
    CONF_KWH_GRID_IMPORT,
    CONF_KWH_HOME,
    CONF_KWH_SOLAR,
    ENERGY_OPTIONS,
)
from .energy_prefs import async_energy_sensors
from .samples import ENERGY_UNITS, derive_home_load, to_float

_LOGGER = logging.getLogger(__name__)

# The day's counters, as the API names them (https://watts-occurr.in/docs/connector-api.md).
COUNTERS: dict[str, str] = {
    CONF_KWH_SOLAR: "generationKwh",
    CONF_KWH_GRID_EXPORT: "exportKwh",
    CONF_KWH_GRID_IMPORT: "gridImportKwh",
    CONF_KWH_HOME: "homeLoadKwh",
    CONF_KWH_BATTERY_CHARGE: "batteryChargeKwh",
    CONF_KWH_BATTERY_DISCHARGE: "batteryDischargeKwh",
}
PAST_DAYS = 30
MAX_DAY_KWH = 5000.0
# More than this since the last statistic (at most ten minutes ago) is a counter that jumped, not energy.
MAX_SINCE_KWH = 50.0

Rows = Mapping[str, list[Mapping[str, Any]]]


def add_up(totals: Mapping[str, float], sensors: Mapping[str, list[str]]) -> dict[str, float]:
    """Each counter's kWh from its sensors' ({entity_id: kWh}); left out when any of them has none."""
    return {
        key: sum(totals[sensor] for sensor in ids)
        for key, ids in sensors.items()
        if ids and all(sensor in totals for sensor in ids)
    }


def day_item(day: date, kwh: Mapping[str, float], *, has_battery: bool) -> dict[str, Any] | None:
    """One day as the API takes it, with home use worked out from the rest when there is no sensor for it."""
    values = dict(kwh)
    if CONF_KWH_HOME not in values:
        home = derive_home_load(
            values.get(CONF_KWH_SOLAR),
            values.get(CONF_KWH_GRID_IMPORT),
            values.get(CONF_KWH_GRID_EXPORT),
            values.get(CONF_KWH_BATTERY_DISCHARGE),
            values.get(CONF_KWH_BATTERY_CHARGE),
            has_grid=True,
            has_battery=has_battery,
        )
        if home is not None:
            values[CONF_KWH_HOME] = home
    item = {COUNTERS[key]: round(max(value, 0.0), 3) for key, value in values.items() if -0.01 <= value <= MAX_DAY_KWH}
    return {"date": day.isoformat(), **item} if item else None


class Meter:
    """Reads the kWh sensors chosen in the options, or else the Energy dashboard's."""

    def __init__(self, hass: HomeAssistant, options: Mapping[str, Any]) -> None:
        """Remember what was chosen; the dashboard is looked at on each read, as it can change."""
        self.hass = hass
        self.options = options

    async def _sensors(self) -> dict[str, list[str]]:
        dashboard = await async_energy_sensors(self.hass)
        return {key: list(self.options.get(key) or dashboard.get(key) or []) for key in ENERGY_OPTIONS}

    async def _statistics(self, ids: set[str], start: datetime, end: datetime, period: str) -> Rows:
        from homeassistant.components.recorder import get_instance  # noqa: PLC0415
        from homeassistant.components.recorder.statistics import statistics_during_period  # noqa: PLC0415

        return await get_instance(self.hass).async_add_executor_job(
            statistics_during_period, self.hass, start, end, ids, period, {"energy": "kWh"}, {"change", "state"}
        )

    async def async_read(self, *, past: bool) -> list[dict[str, Any]]:
        """Today so far, and with `past` each of the last 30 days: [{date, generationKwh, ...}]. Never raises."""
        try:
            return await self._async_read(past)
        except Exception:  # noqa: BLE001 - readings go out without the day's energy
            _LOGGER.debug("Couldn't read the day's energy", exc_info=True)
            return []

    async def _async_read(self, past: bool) -> list[dict[str, Any]]:
        if "recorder" not in self.hass.config.components:
            return []
        sensors = await self._sensors()
        ids = {sensor for chosen in sensors.values() for sensor in chosen}
        if not ids:
            return []
        has_battery = bool(
            sensors[CONF_KWH_BATTERY_CHARGE]
            or sensors[CONF_KWH_BATTERY_DISCHARGE]
            or any(self.options.get(key) for key in (CONF_BATTERY_NET, CONF_BATTERY_CHARGE, CONF_BATTERY_DISCHARGE))
        )
        now = dt_util.utcnow()
        midnight = dt_util.start_of_local_day()
        items: list[dict[str, Any] | None] = []
        if past:
            first = dt_util.start_of_local_day(midnight.date() - timedelta(days=PAST_DAYS))
            rows = await self._statistics(ids, first, midnight, "day")
            days = past_days(rows, first.date(), midnight.date())
            items += [
                day_item(day, add_up(totals, sensors), has_battery=has_battery) for day, totals in sorted(days.items())
            ]
        rows = await self._statistics(ids, midnight, now, "5minute")
        today = {sensor: self._so_far(sensor, rows[sensor]) for sensor in ids if rows.get(sensor)}
        items.append(day_item(midnight.date(), add_up(today, sensors), has_battery=has_battery))
        return [item for item in items if item]

    def _so_far(self, sensor: str, rows: list[Mapping[str, Any]]) -> float:
        """Today's kWh: the statistics so far, and what the sensor has counted since the last of them."""
        total = sum(row.get("change") or 0.0 for row in rows)
        state = self.hass.states.get(sensor)
        value = to_float(state.state) if state else None
        unit = ENERGY_UNITS.get(state.attributes.get("unit_of_measurement", "")) if state else None
        last = rows[-1].get("state")
        if value is not None and unit is not None and last is not None:
            since = value * unit - last
            if 0 < since <= MAX_SINCE_KWH:
                total += since
        return total


def past_days(rows: Rows, first: date, today: date) -> dict[date, dict[str, float]]:
    """{day: {entity_id: kWh}} from daily statistics, before `today`.

    A sensor's first day counts only if it began before the window.
    """
    days: dict[date, dict[str, float]] = {}
    for sensor, values in rows.items():
        for index, row in enumerate(values):
            day = dt_util.as_local(dt_util.utc_from_timestamp(row["start"])).date()
            change = row.get("change")
            if change is None or day >= today or (index == 0 and day > first):
                continue
            days.setdefault(day, {})[sensor] = change
    return days
