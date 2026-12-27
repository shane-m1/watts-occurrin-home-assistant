"""Past readings read from Home Assistant's real recorder."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
)

from custom_components.watts_occurrin.history import async_past_rows


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """The recorder must be set up before the integrations."""


async def test_power_sensors_are_read_back_in_kw(hass: HomeAssistant, freezer) -> None:
    start = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    attributes = {"unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"}
    assert await async_setup_component(hass, "sensor", {})
    for i, watts in enumerate((1000, 2000)):
        slot = start + timedelta(minutes=5 * i)
        freezer.move_to(slot + timedelta(seconds=1))
        hass.states.async_set("sensor.pv_power", str(watts), attributes)
        await async_wait_recording_done(hass)
        freezer.move_to(slot + timedelta(minutes=5, seconds=10))
        do_adhoc_statistics(hass, start=slot)
        await async_wait_recording_done(hass)
    rows = await async_past_rows(hass, {"solar": "sensor.pv_power"}, start + timedelta(hours=1))
    assert [row["m"]["generationKw"] for row in rows] == pytest.approx([1.0, 2.0], abs=0.01)
