"""Each day's kWh from a real recorder: today so far with every push, the past 30 days once a day."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder.models import StatisticData, StatisticMeanType, StatisticMetaData
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
)

from custom_components.watts_occurrin.const import DEFAULT_API_URL, DOMAIN
from custom_components.watts_occurrin.energy_prefs import energy_sensors
from custom_components.watts_occurrin.meter import Meter

from .conftest import OWNER, TOKEN
from .test_uploader import run_minutes

NOON = datetime(2026, 12, 24, 12, 0, 30, tzinfo=UTC)
KWH = {"device_class": "energy", "state_class": "total_increasing", "unit_of_measurement": "kWh"}
PREFS = {
    "energy_sources": [
        {"type": "solar", "stat_energy_from": "sensor.pv_east"},
        {"type": "solar", "stat_energy_from": "sensor.pv_west"},
        {
            "type": "grid",
            "flow_from": [{"stat_energy_from": "sensor.import_day"}, {"stat_energy_from": "sensor.import_night"}],
            "flow_to": [{"stat_energy_to": "sensor.export"}],
        },
    ]
}
SENSORS = ("sensor.pv_east", "sensor.pv_west", "sensor.import_day", "sensor.import_night", "sensor.export")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """The recorder has to come before hass."""
    yield


@pytest.fixture
def dashboard():
    """An Energy dashboard with two arrays and two tariffs."""
    with patch("custom_components.watts_occurrin.energy_prefs._async_preferences", return_value=PREFS) as preferences:
        yield preferences


async def history(hass: HomeAssistant, sensor: str, first: datetime, hours: int, each: float) -> float:
    """Hourly long-term statistics of a counter going up by `each` kWh an hour."""
    async_import_statistics(
        hass,
        StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=None,
            source="recorder",
            statistic_id=sensor,
            unit_class="energy",
            unit_of_measurement="kWh",
        ),
        [
            StatisticData(start=first + timedelta(hours=i), state=(i + 1) * each, sum=(i + 1) * each)
            for i in range(hours)
        ],
    )
    return hours * each


async def count(hass: HomeAssistant, freezer: FrozenDateTimeFactory, sensor: str, start: datetime, values) -> None:
    """Let the recorder see a counter move, one value in each five minutes from `start`."""
    for i, value in enumerate(values):
        slot = start + timedelta(minutes=5 * i)
        freezer.move_to(slot + timedelta(minutes=1))
        hass.states.async_set(sensor, str(value), KWH)
        await async_wait_recording_done(hass)
        freezer.move_to(slot + timedelta(minutes=5, seconds=10))
        do_adhoc_statistics(hass, start=slot)
        await async_wait_recording_done(hass)


def test_the_dashboard_adds_up_every_array_and_tariff():
    assert energy_sensors(PREFS) == {
        "solar_kwh": ["sensor.pv_east", "sensor.pv_west"],
        "grid_import_kwh": ["sensor.import_day", "sensor.import_night"],
        "grid_export_kwh": ["sensor.export"],
    }
    # The newer layout, and a total that is partly external statistics is left out rather than sent short.
    assert energy_sensors(
        {
            "energy_sources": [
                {"type": "grid", "stat_energy_from": "sensor.imp", "stat_energy_to": None},
                {"type": "battery", "stat_energy_from": "sensor.out", "stat_energy_to": "sensor.in"},
                {"type": "solar", "stat_energy_from": "sensor.pv"},
                {"type": "solar", "stat_energy_from": "cloud:pv"},
            ]
        }
    ) == {
        "grid_import_kwh": ["sensor.imp"],
        "battery_discharge_kwh": ["sensor.out"],
        "battery_charge_kwh": ["sensor.in"],
    }
    assert energy_sensors(None) == {}


async def test_today_is_the_statistics_so_far_plus_what_was_counted_since(hass: HomeAssistant, freezer) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    assert await async_setup_component(hass, "sensor", {})
    await count(hass, freezer, "sensor.pv", NOON.replace(hour=11, minute=0, second=0), [10.0, 10.2, 10.9])
    meter = Meter(hass, {"solar_kwh": ["sensor.pv"]})
    assert await meter.async_read(past=False) == [{"date": "2026-12-24", "generationKwh": 0.9}]
    # A minute later the counter has moved, before the next statistic.
    hass.states.async_set("sensor.pv", "11050", {**KWH, "unit_of_measurement": "Wh"})
    assert await meter.async_read(past=False) == [{"date": "2026-12-24", "generationKwh": 1.05}]
    # A counter that went back to zero adds nothing, and one that isn't there takes nothing away.
    hass.states.async_set("sensor.pv", "0.1", KWH)
    assert (await meter.async_read(past=False))[0]["generationKwh"] == 0.9
    assert await Meter(hass, {"solar_kwh": ["sensor.pv", "sensor.gone"]}).async_read(past=False) == []


async def test_past_days_follow_the_local_day_and_work_out_home_use(hass: HomeAssistant, freezer, dashboard) -> None:
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to(NOON)
    first = datetime(2026, 11, 1, tzinfo=UTC)
    hours = int((NOON.replace(minute=0, second=0) - first).total_seconds() // 3600)
    for sensor, each in zip(SENSORS, (0.1, 0.2, 0.5, 0.25, 0.05), strict=True):
        await history(hass, sensor, first, hours, each)
    await async_wait_recording_done(hass)
    days = await Meter(hass, {}).async_read(past=True)
    assert [d["date"] for d in days][0] == "2026-11-24" and days[-1]["date"] == "2026-12-23"
    assert len(days) == 30
    assert days[-1] == {
        "date": "2026-12-23",
        "generationKwh": 7.2,
        "gridImportKwh": 18.0,
        "exportKwh": 1.2,
        "homeLoadKwh": 24.0,
    }


async def test_a_sensor_added_part_way_through_a_day_does_not_make_that_day_look_low(
    hass: HomeAssistant, freezer
) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOON)
    await history(hass, "sensor.pv", datetime(2026, 12, 21, 13, tzinfo=UTC), 71, 0.1)
    await async_wait_recording_done(hass)
    days = await Meter(hass, {"solar_kwh": ["sensor.pv"]}).async_read(past=True)
    assert [d["date"] for d in days] == ["2026-12-22", "2026-12-23"]


async def test_every_push_has_today_and_the_past_days_go_once_a_day(
    hass: HomeAssistant, watts, freezer, dashboard
) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOON)
    past = [{"date": "2026-12-23", "generationKwh": 8.7}]
    asked = []

    async def read(self, *, past):
        asked.append(past)
        day = {"date": datetime.now(UTC).date().isoformat(), "generationKwh": 2.1}
        return [{"date": "2026-12-23", "generationKwh": 8.7}, day] if past else [day]

    hass.states.async_set("sensor.pv_power", "3210", {"unit_of_measurement": "W"})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OWNER,
        options={"solar": "sensor.pv_power"},
        data={"api_url": DEFAULT_API_URL, "session_token": TOKEN, "owner_id": OWNER},
    )
    entry.add_to_hass(hass)
    with patch.object(Meter, "async_read", read):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await run_minutes(hass, freezer, 11)
        # Straight after set-up, then on the five-minute slots.
        assert asked == [True, False, False]
        assert watts.energy[0] == [*past, {"date": "2026-12-24", "generationKwh": 2.1}]
        assert watts.energy[1] == [{"date": "2026-12-24", "generationKwh": 2.1}]
        # The next day's first pushes wait for yesterday's last hour.
        freezer.move_to(datetime(2026, 12, 25, 0, 2, 30, tzinfo=UTC))
        asked.clear()
        await run_minutes(hass, freezer, 19)
        assert asked == [False, False, True, False]
        # An API that refuses the energy still gets the readings, at once.
        watts.refuse_energy = True
        before = len(watts.pushes)
        await run_minutes(hass, freezer, 10)
        assert len(watts.pushes) == before + 2
        assert watts.energy[-2:] == [None, None]
        assert len(asked) == 5, "and isn't asked again until a restart"
