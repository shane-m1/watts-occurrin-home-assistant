"""The system's own details: export limit, battery and inverter."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from homeassistant.core import HomeAssistant

from custom_components.watts_occurrin.details import describe, read_details

from .test_uploader import OPTIONS, run_minutes, set_up

NOON = datetime(2026, 12, 19, 12, 0, 30, tzinfo=UTC)
DETAILS = {
    "export_limit": "number.limit",
    "battery_size": "sensor.size",
    "battery_max_power": "sensor.power",
    "inverter_rating": "sensor.rating",
    "inverter_make": "Sungrow",
    "inverter_model": " <SH10RT>\n",
}
SYSTEM = {
    "exportLimitKw": 3.68,
    "batteries": [{"capacityKwh": 9.6, "maxKw": 5.0}],
    "inverter": {"manufacturer": "Sungrow", "model": "SH10RT", "ratedAcKw": 10.0},
}
NOTHING = {"exportLimitKw": None, "batteries": None, "inverter": None}


@pytest.fixture
def details(hass: HomeAssistant) -> None:
    hass.states.async_set("number.limit", "3680", {"unit_of_measurement": "W", "max": 10000})
    hass.states.async_set("sensor.size", "9600", {"unit_of_measurement": "Wh"})
    hass.states.async_set("sensor.power", "5", {"unit_of_measurement": "kW"})
    hass.states.async_set("sensor.rating", "10", {"unit_of_measurement": "kW"})


async def test_details_are_read_in_kw_and_kwh(hass: HomeAssistant, details) -> None:
    assert read_details(hass, DETAILS) == (SYSTEM, True)
    assert describe(SYSTEM) == "export limit 3.68 kW, battery 9.6 kWh (5 kW), inverter Sungrow SH10RT, 10 kW"
    assert read_details(hass, {}) == (NOTHING, True)
    assert describe(NOTHING) is None


async def test_what_the_api_would_refuse_is_left_to_the_owner(hass: HomeAssistant, details) -> None:
    hass.states.async_set("number.limit", "10000", {"unit_of_measurement": "W", "max": 10000})
    hass.states.async_set("sensor.size", "0", {"unit_of_measurement": "kWh"})
    hass.states.async_set("sensor.rating", "0", {"unit_of_measurement": "W"})
    system, complete = read_details(hass, DETAILS)
    assert complete and system["exportLimitKw"] is None and system["batteries"] is None
    assert system["inverter"] == {"manufacturer": "Sungrow", "model": "SH10RT", "ratedAcKw": None}
    # A limit of 0 is a real one: some homes may not export at all.
    hass.states.async_set("number.limit", "0", {"unit_of_measurement": "W", "max": 10000})
    assert read_details(hass, DETAILS)[0]["exportLimitKw"] == 0


async def test_details_go_with_the_first_push_and_once_a_day(hass: HomeAssistant, watts, freezer, details) -> None:
    await set_up(hass, freezer, NOON, {**OPTIONS, **DETAILS})
    await run_minutes(hass, freezer, 11)
    assert watts.system == [SYSTEM, None, None]
    freezer.move_to(datetime(2026, 12, 20, 12, 0, 30, tzinfo=UTC))
    watts.system.clear()
    await run_minutes(hass, freezer, 11)
    assert watts.system[0] == SYSTEM and set(map(str, watts.system[1:])) == {"None"}


async def test_with_nothing_chosen_the_app_is_told_so_once(hass: HomeAssistant, watts, freezer) -> None:
    await set_up(hass, freezer, NOON)
    await run_minutes(hass, freezer, 6)
    assert watts.system == [NOTHING, None]


async def test_a_sensor_still_starting_up_goes_when_it_answers(hass: HomeAssistant, watts, freezer, details) -> None:
    hass.states.async_set("sensor.size", "unavailable")
    await set_up(hass, freezer, NOON, {**OPTIONS, **DETAILS})
    assert watts.system == [{k: v for k, v in SYSTEM.items() if k != "batteries"}], "the app keeps its last battery"
    hass.states.async_set("sensor.size", "9600", {"unit_of_measurement": "Wh"})
    await run_minutes(hass, freezer, 11)
    assert watts.system[1:] == [SYSTEM, None]


async def test_refused_details_never_hold_up_the_readings(hass: HomeAssistant, watts, freezer, details) -> None:
    watts.refuse_system = watts.refuse_energy = True
    await set_up(hass, freezer, NOON, {**OPTIONS, **DETAILS})
    await run_minutes(hass, freezer, 6)
    assert len(watts.pushes) == 2 and watts.system == [None, None]
