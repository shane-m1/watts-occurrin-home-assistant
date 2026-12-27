"""Past five-minute readings from Home Assistant's own recorder, for the graphs before the integration was added.

The recorder keeps five-minute statistics for about ten days (its purge setting), for sensors that have them.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import RETENTION
from .samples import SLOT_SECONDS, Reader

_LOGGER = logging.getLogger(__name__)


async def async_past_rows(
    hass: HomeAssistant, options: Mapping[str, Any], end: datetime
) -> list[dict[str, Any]] | None:
    """One row per five minutes before `end`, oldest first, shaped like the uploader's queue.

    None if the recorder couldn't be read, so it is tried again.
    """
    if "recorder" not in hass.config.components:
        return []
    ids = set(Reader(options).entity_ids)
    if not ids:
        return []
    try:
        from homeassistant.components.recorder import get_instance  # noqa: PLC0415
        from homeassistant.components.recorder.statistics import statistics_during_period  # noqa: PLC0415

        found = await get_instance(hass).async_add_executor_job(
            statistics_during_period,
            hass,
            dt_util.utcnow() - RETENTION + timedelta(hours=1),
            end,
            ids,
            "5minute",
            {"power": "kW", "energy": "kWh"},
            {"mean", "change"},
        )
        return rows_from(options, found, end.timestamp())
    except Exception:  # noqa: BLE001 - live readings carry on without the past ones
        _LOGGER.debug("Couldn't read past readings", exc_info=True)
        return None


def rows_from(
    options: Mapping[str, Any], found: Mapping[str, list[Mapping[str, Any]]], end: float
) -> list[dict[str, Any]]:
    """Turn five-minute statistics into queue rows: a power sensor's mean, or a counter's rise as average power."""
    slots: dict[int, dict[str, tuple[str, str]]] = {}
    for sensor, values in found.items():
        for row in values:
            if row.get("mean") is not None:
                # The battery level is a percentage; anything else with a mean is power, converted to kW.
                state = (str(row["mean"]), "%" if sensor == options.get("battery_soc") else "kW")
            elif row.get("change") is not None:
                state = (str(row["change"] * (3600 / SLOT_SECONDS)), "kW")
            else:
                continue
            slots.setdefault(int(row["start"]), {})[sensor] = state
    reader = Reader(options)
    rows = []
    for start in sorted(slots):
        # The slot's last minute, which marks it as a finished five minutes (samples.slot_samples).
        when = start + SLOT_SECONDS - 60
        if when >= end:
            continue
        if metrics := reader.read(slots[start].get, dt_util.utc_from_timestamp(when)):
            rows.append({"t": when, "m": metrics})
    return rows
