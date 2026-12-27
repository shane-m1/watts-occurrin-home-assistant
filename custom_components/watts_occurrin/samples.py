"""Turn Home Assistant sensor states into Watts Occurrin’ readings.

Pure Python with no Home Assistant imports, so the conversion and batching rules
can be tested on their own.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .const import (
    CONF_BATTERY_CHARGE,
    CONF_BATTERY_DISCHARGE,
    CONF_BATTERY_NET,
    CONF_BATTERY_NET_CHARGE_POSITIVE,
    CONF_BATTERY_SOC,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_GRID_NET,
    CONF_GRID_NET_EXPORT_POSITIVE,
    CONF_HOME,
    CONF_SOLAR,
    MAX_BATCH_SAMPLES,
    PV_OPTIONS,
)

POWER_UNITS: dict[str, float] = {"W": 0.001, "kW": 1.0, "MW": 1000.0}
ENERGY_UNITS: dict[str, float] = {"Wh": 0.001, "kWh": 1.0, "MWh": 1000.0}

MAX_KW = 1000.0
SLOT_SECONDS = 300

# Rates from energy counters are worked out over this window, because counters
# usually step in 0.01 or 0.1 kWh and a one-minute difference is too coarse.
RATE_WINDOW_SECONDS = 300
RATE_MIN_SPAN_SECONDS = 50

State = tuple[str, str | None]
"""A sensor's state string and its unit of measurement."""


def to_float(state: str) -> float | None:
    """Parse a sensor state, or None when it is unknown, unavailable or not a number."""
    try:
        value = float(state)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def is_energy_unit(unit: str | None) -> bool:
    """Whether a unit is an energy counter rather than power."""
    return unit in ENERGY_UNITS


@dataclass
class EnergyRate:
    """Average power from a cumulative energy counter, in kW."""

    points: deque[tuple[float, float]] = field(default_factory=deque)

    def update(self, when: float, kwh: float) -> float | None:
        """Add a counter reading (seconds, kWh) and return the average power, if known yet."""
        if self.points and kwh < self.points[-1][1]:
            # The counter reset (daily counters do at midnight): start again.
            self.points.clear()
        self.points.append((when, kwh))
        while len(self.points) > 2 and when - self.points[1][0] >= RATE_WINDOW_SECONDS:
            self.points.popleft()
        first_when, first_kwh = self.points[0]
        span = when - first_when
        if span < RATE_MIN_SPAN_SECONDS:
            return None
        return (kwh - first_kwh) / (span / 3600)


class SensorReader:
    """Reads one Home Assistant sensor as kW, from a power sensor or an energy counter."""

    def __init__(self, entity_id: str) -> None:
        """Remember the entity to read."""
        self.entity_id = entity_id
        self._rate = EnergyRate()

    def read(self, state: State | None, when: float) -> float | None:
        """Return kW (signed, as the sensor reports it), or None when it can't be read."""
        if state is None:
            return None
        value = to_float(state[0])
        unit = state[1]
        if value is None:
            return None
        if unit in POWER_UNITS:
            return value * POWER_UNITS[unit]
        if unit in ENERGY_UNITS:
            return self._rate.update(when, value * ENERGY_UNITS[unit])
        return None


def _magnitude(value: float | None) -> float | None:
    """A non-negative reading, as the API wants. Tiny negatives (sensor noise) become 0."""
    if value is None:
        return None
    return max(value, 0.0)


def _split(net: float | None) -> tuple[float | None, float | None]:
    """Split a signed reading into (positive part, negative part) magnitudes."""
    if net is None:
        return None, None
    return max(net, 0.0), max(-net, 0.0)


class Reader:
    """Reads the configured sensors into one row of readings."""

    def __init__(self, options: Mapping[str, Any]) -> None:
        """Set up a reader for each configured sensor."""
        self.options = dict(options)
        self._readers: dict[str, SensorReader] = {}
        for key in (
            CONF_SOLAR,
            CONF_HOME,
            CONF_GRID_IMPORT,
            CONF_GRID_EXPORT,
            CONF_GRID_NET,
            CONF_BATTERY_CHARGE,
            CONF_BATTERY_DISCHARGE,
            CONF_BATTERY_NET,
            *PV_OPTIONS,
        ):
            if entity_id := self.options.get(key):
                self._readers[key] = SensorReader(entity_id)

    @property
    def entity_ids(self) -> list[str]:
        """Every entity this reader looks at."""
        ids = [reader.entity_id for reader in self._readers.values()]
        if soc := self.options.get(CONF_BATTERY_SOC):
            ids.append(soc)
        return ids

    def _kw(self, key: str, get: Callable[[str], State | None], when: float) -> float | None:
        reader = self._readers.get(key)
        return reader.read(get(reader.entity_id), when) if reader else None

    def read(self, get: Callable[[str], State | None], when: datetime) -> dict[str, float]:
        """Read every sensor now and return the readings as {metric: value}."""
        seconds = when.timestamp()
        kw = {key: self._kw(key, get, seconds) for key in self._readers}

        generation = _magnitude(kw.get(CONF_SOLAR))

        has_grid = (
            CONF_GRID_NET in self._readers or CONF_GRID_IMPORT in self._readers or CONF_GRID_EXPORT in self._readers
        )
        if CONF_GRID_NET in self._readers:
            net = kw[CONF_GRID_NET]
            if net is not None and self.options.get(CONF_GRID_NET_EXPORT_POSITIVE):
                net = -net
            grid_import, export = _split(net)
        else:
            grid_import = _magnitude(kw.get(CONF_GRID_IMPORT))
            export = _magnitude(kw.get(CONF_GRID_EXPORT))

        has_battery = (
            CONF_BATTERY_NET in self._readers
            or CONF_BATTERY_CHARGE in self._readers
            or CONF_BATTERY_DISCHARGE in self._readers
        )
        if CONF_BATTERY_NET in self._readers:
            net = kw[CONF_BATTERY_NET]
            if net is not None and self.options.get(CONF_BATTERY_NET_CHARGE_POSITIVE):
                net = -net
            discharge, charge = _split(net)
        else:
            discharge = _magnitude(kw.get(CONF_BATTERY_DISCHARGE))
            charge = _magnitude(kw.get(CONF_BATTERY_CHARGE))

        if CONF_HOME in self._readers:
            home = _magnitude(kw[CONF_HOME])
        else:
            home = derive_home_load(
                generation, grid_import, export, discharge, charge, has_grid=has_grid, has_battery=has_battery
            )

        soc = None
        if entity_id := self.options.get(CONF_BATTERY_SOC):
            state = get(entity_id)
            soc = to_float(state[0]) if state else None
            if soc is not None and not 0 <= soc <= 100:
                soc = None

        row = {
            "generationKw": generation,
            "exportKw": export if has_grid else None,
            "gridImportKw": grid_import if has_grid else None,
            "homeLoadKw": home,
            "batteryChargeKw": charge if has_battery else None,
            "batteryDischargeKw": discharge if has_battery else None,
            "batteryPercent": soc,
            **{f"{key}Kw": _magnitude(kw.get(key)) for key in PV_OPTIONS},
        }
        # Leave out what couldn't be read: 0 would show as a real zero.
        return {
            metric: round(value, 3)
            for metric, value in row.items()
            if value is not None and value <= (100 if metric == "batteryPercent" else MAX_KW)
        }


def derive_home_load(
    generation: float | None,
    grid_import: float | None,
    export: float | None,
    discharge: float | None,
    charge: float | None,
    *,
    has_grid: bool,
    has_battery: bool,
) -> float | None:
    """House consumption from the other flows, when no home sensor is chosen."""
    if generation is None or not has_grid or grid_import is None or export is None:
        return None
    if has_battery and (discharge is None or charge is None):
        return None
    load = generation + grid_import - export + (discharge or 0.0) - (charge or 0.0)
    return max(load, 0.0)


def iso(seconds: int) -> str:
    """UTC ISO 8601 with a trailing Z, as the API wants."""
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def slot_samples(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One five-minute slot's samples, stamped with its last reading of each metric.

    A finished slot is the average of its readings, so a kettle that came and went still counts. The battery's level
    is where it ended. A slot still going, at the end of the queue, is the newest reading: what the app shows as now.
    """
    finished = rows[-1]["t"] % SLOT_SECONDS >= SLOT_SECONDS - 60
    values: dict[str, list[tuple[int, float]]] = {}
    for row in rows:
        for metric, value in row["m"].items():
            values.setdefault(metric, []).append((row["t"], value))
    return [
        {
            "metric": metric,
            "value": round(sum(v for _, v in taken) / len(taken), 3)
            if finished and metric != "batteryPercent"
            else taken[-1][1],
            "at": iso(taken[-1][0]),
        }
        for metric, taken in values.items()
    ]


def build_batch(rows: list[dict[str, Any]], limit: int = MAX_BATCH_SAMPLES) -> tuple[list[dict[str, Any]], int]:
    """Build one push from queued rows, oldest first.

    Rows are {"t": epoch seconds, "m": {metric: value}}, one per minute. The API keeps one value per metric and
    five-minute slot, so sending just that loses nothing it would keep, and a 500-sample push clears hours of
    backlog. Returns the samples and how many rows from the front of the queue they cover.
    """
    samples: list[dict[str, Any]] = []
    consumed = 0
    count = len(rows)
    while consumed < count:
        slot = rows[consumed]["t"] // SLOT_SECONDS
        end = consumed + 1
        while end < count and rows[end]["t"] // SLOT_SECONDS == slot:
            end += 1
        found = slot_samples(rows[consumed:end])
        if samples and len(samples) + len(found) > limit:
            break
        samples.extend(found)
        consumed = end
    return samples, consumed
