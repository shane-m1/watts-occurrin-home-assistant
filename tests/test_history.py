"""Past five-minute readings: what the recorder holds becomes rows, sent beside the live ones when the API asks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant

from custom_components.watts_occurrin.history import rows_from

from .test_uploader import START, run_minutes, set_up

SLOT = 1_797_000_000 // 300 * 300


def test_statistics_become_one_row_per_slot_in_kw() -> None:
    options = {"solar": "sensor.pv", "grid_import": "sensor.imported", "battery_soc": "sensor.soc"}
    found = {
        "sensor.pv": [{"start": SLOT, "mean": 2.5}, {"start": SLOT + 300, "mean": 3.0}],
        # A counter: 0.1 kWh in five minutes is 1.2 kW.
        "sensor.imported": [{"start": SLOT, "change": 0.1}],
        "sensor.soc": [{"start": SLOT, "mean": 55}],
    }
    rows = rows_from(options, found, SLOT + 10_000)
    assert [row["t"] for row in rows] == [SLOT + 240, SLOT + 540]
    assert rows[0]["m"] == {"generationKw": 2.5, "gridImportKw": 1.2, "exportKw": 0.0, "batteryPercent": 55} or rows[0][
        "m"
    ] == {"generationKw": 2.5, "gridImportKw": 1.2, "batteryPercent": 55}
    # Nothing from the slot the live readings have started on.
    assert len(rows_from(options, found, SLOT + 500)) == 1


async def test_past_readings_go_with_the_live_ones_once_per_ask(hass: HomeAssistant, watts, freezer) -> None:
    asked = []
    first = START - timedelta(days=3)
    past = [{"t": int(first.timestamp()) + i * 300, "m": {"generationKw": 1.0, "exportKw": 0.5}} for i in range(600)]

    async def read(_hass, _options, end):
        asked.append(end)
        return list(past)

    watts.history = "2026-12-19T12:00:00Z"
    with patch("custom_components.watts_occurrin.uploader.async_past_rows", read):
        entry = await set_up(hass, freezer, START)
        await run_minutes(hass, freezer, 31)
        uploader = entry.runtime_data
        assert len(asked) == 1
        assert uploader.past_readings == []
        assert uploader.history_sent == watts.history
        old = [s for _, samples in watts.pushes for s in samples if s["at"] < "2026-12-19"]
        assert len(old) == 1200
        # Every push still carried the newest readings.
        for at, samples in watts.pushes:
            newest = max(s["at"] for s in samples)
            assert datetime.fromisoformat(newest.replace("Z", "+00:00")) >= at.astimezone(UTC) - timedelta(minutes=6)

        # A new ask (from the app's Admin page) reads them again.
        watts.history = "2026-12-20T09:00:00Z"
        await run_minutes(hass, freezer, 6)
        assert len(asked) == 2
