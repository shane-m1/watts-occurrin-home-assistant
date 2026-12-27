"""Pairing with a connection code and choosing sensors."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.components.energy.data import async_get_manager
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.watts_occurrin.config_flow import is_safe_address, just_started
from custom_components.watts_occurrin.const import DEFAULT_API_URL, DOMAIN
from custom_components.watts_occurrin.energy_prefs import async_suggest, combine

from .conftest import CODE, OWNER, TOKEN

PREFS = {
    "energy_sources": [
        {"type": "solar", "stat_energy_from": "sensor.pv_energy", "stat_rate": "sensor.pv_power"},
        {
            "type": "grid",
            "flow_from": [{"stat_energy_from": "sensor.grid_in"}],
            "flow_to": [{"stat_energy_to": "sensor.grid_out"}],
            "power": [{"stat_rate": "sensor.grid_power", "power_config": {"stat_rate_inverted": "sensor.grid_power"}}],
        },
        {
            "type": "battery",
            "stat_energy_from": "sensor.bat_out",
            "stat_energy_to": "sensor.bat_in",
            "power_config": {"stat_rate": "sensor.bat_power"},
            "stat_soc": "sensor.bat_soc",
        },
    ],
    "device_consumption": [],
}


@pytest.fixture(autouse=True)
def long_running():
    """Home Assistant started a while ago, unless a test says otherwise."""
    with patch("custom_components.watts_occurrin.config_flow.just_started", return_value=False) as started:
        yield started


def add_sensors(hass: HomeAssistant) -> None:
    for entity_id, unit, device_class in (
        ("sensor.pv_power", "W", "power"),
        ("sensor.grid_power", "W", "power"),
        ("sensor.bat_power", "W", "power"),
        ("sensor.bat_soc", "%", "battery"),
    ):
        hass.states.async_set(entity_id, "100", {"unit_of_measurement": unit, "device_class": device_class})


async def save(hass: HomeAssistant, result, manager=None):
    """Past the check page."""
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "check"
    manager = manager or hass.config_entries.flow
    with patch("custom_components.watts_occurrin.async_setup_entry", return_value=True):
        return await manager.async_configure(result["flow_id"], {"next_step_id": "save"})


async def start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})


async def test_pair_then_choose_sensors_suggested_from_energy_dashboard(hass: HomeAssistant, watts) -> None:
    add_sensors(hass)
    result = await start(hass)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "wrong-code"})
    assert result["errors"] == {"base": "invalid_code"}

    # The Energy dashboard's own settings store, filled in as Home Assistant's UI would.
    manager = await async_get_manager(hass)
    await manager.async_update(PREFS)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE.lower()})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "sensors"
    assert watts.connection == {"vendor": "homeassistant", "serial": "home-assistant", "kind": "push"}

    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if getattr(key, "description", None)
    }
    assert suggested["solar"] == "sensor.pv_power"
    assert suggested["grid_net"] == "sensor.grid_power"
    assert suggested["battery_net"] == "sensor.bat_power"
    assert suggested["battery_soc"] == "sensor.bat_soc"
    defaults = {
        str(key): key.default() for key in result["data_schema"].schema if callable(getattr(key, "default", None))
    }
    assert defaults["grid_net_export_positive"] is True, "stat_rate_inverted means positive is export"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "solar": "sensor.pv_power",
            "grid_net": "sensor.grid_power",
            "separate": {"grid_import": "sensor.pv_power"},
            "strings": {},
            "daily": {},
            "details": {},
        },
    )
    assert result["errors"] == {"grid_net": "grid_both"}

    with patch("custom_components.watts_occurrin.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "solar": "sensor.pv_power",
                "grid_net": "sensor.grid_power",
                "grid_net_export_positive": True,
                "battery_net": "sensor.bat_power",
                "battery_net_charge_positive": False,
                "battery_soc": "sensor.bat_soc",
                **NO_SECTIONS,
            },
        )
    result = await save(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Sunny Side"
    assert result["data"] == {"api_url": DEFAULT_API_URL, "session_token": TOKEN, "owner_id": OWNER}
    assert result["options"] == {
        "solar": "sensor.pv_power",
        "grid_net": "sensor.grid_power",
        "grid_net_export_positive": True,
        "battery_net": "sensor.bat_power",
        "battery_net_charge_positive": False,
        "battery_soc": "sensor.bat_soc",
    }
    assert result["result"].unique_id == OWNER


async def test_account_must_have_a_profile_and_no_other_inverter(hass: HomeAssistant, watts) -> None:
    watts.profile = None
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["errors"] == {"base": "profile_required"}

    watts.profile = {"displayName": "Windmill"}
    watts.connection = {"vendor": "foxess", "serial": "TEST-1", "kind": "poll"}
    watts.valid_codes.add("ABCD2345")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "ABCD-2345"})
    assert result["errors"] == {"base": "already_connected"}

    watts.offline = True
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "ABCD-2345"})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_the_same_account_cannot_be_added_twice(hass: HomeAssistant, watts) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id=OWNER, data={}).add_to_hass(hass)
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_reauth_takes_a_new_code_for_the_same_account(hass: HomeAssistant, watts) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OWNER,
        data={"api_url": DEFAULT_API_URL, "session_token": "old", "owner_id": OWNER},
        options={"solar": "sensor.pv_power"},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.watts_occurrin.async_setup_entry", return_value=True):
        result = await entry.start_reauth_flow(hass)
        assert result["step_id"] == "reauth_confirm"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data["session_token"] == TOKEN


async def test_options_change_sensors(hass: HomeAssistant, watts) -> None:
    add_sensors(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OWNER,
        data={"api_url": DEFAULT_API_URL, "session_token": TOKEN, "owner_id": OWNER},
        options={"solar": "sensor.pv_power"},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.watts_occurrin.async_setup_entry", return_value=True):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "solar": "sensor.pv_power",
                "battery_net": "sensor.bat_power",
                "separate": {"battery_charge": "sensor.pv_power"},
                "strings": {},
                "daily": {},
                "details": {},
            },
        )
        assert result["errors"] == {"battery_net": "battery_both"}
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"solar": "sensor.pv_power", "battery_soc": "sensor.bat_soc", **NO_SECTIONS}
        )
    result = await save(hass, result, hass.config_entries.options)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        "solar": "sensor.pv_power",
        "battery_soc": "sensor.bat_soc",
        "grid_net_export_positive": False,
        "battery_net_charge_positive": False,
    }


def test_talks_to_the_api_over_https_only() -> None:
    # Readings and the session token go to this address, so it must never be plain HTTP.
    assert DEFAULT_API_URL.startswith("https://")
    assert is_safe_address("https://api.example/api/v1") and is_safe_address("http://localhost:7071/api/v1")
    assert not is_safe_address("http://api.example/api/v1") and not is_safe_address("http://localhost.example")


FOX = {
    "pvpower": "kW",
    "pv1power": "kW",
    "meterpower": "kW",
    "meterpower2": "kW",
    "invbatpower": "kW",
    "loadspower": "kW",
    "generationpower": "kW",
    "soc": "%",
    "pvenergytotal": "kWh",
    "pvenergytotal_today": "kWh",
    "gridconsumption": "kWh",
    "feedin": "kWh",
    "chargeenergytotal": "kWh",
    "dischargeenergytotal": "kWh",
    "loads": "kWh",
}


def add_fox(hass: HomeAssistant) -> str:
    """A Fox inverter through Predbat, and how its sensors' names start."""
    for name, unit in FOX.items():
        hass.states.async_set(f"sensor.predbat_fox_test1_{name}", "1", {"unit_of_measurement": unit})
    for name, state, attributes in (
        ("sensor.{}info", "Home", {"deviceType": "KH10.5"}),
        ("sensor.{}inverter_capacity", "10500.0", {"unit_of_measurement": "W"}),
        ("sensor.{}battery_capacity", "34.56", {"unit_of_measurement": "kWh"}),
        ("number.{}setting_exportlimit", "3680", {"unit_of_measurement": "W", "min": 0, "max": 30000}),
    ):
        hass.states.async_set(name.format("predbat_fox_test1_"), state, attributes)
    return "predbat_fox_test1_"


FOX_DETAILS = {
    "export_limit": "number.predbat_fox_test1_setting_exportlimit",
    "battery_size": "sensor.predbat_fox_test1_battery_capacity",
    "inverter_rating": "sensor.predbat_fox_test1_inverter_capacity",
    "inverter_make": "Fox ESS",
    "inverter_model": "KH10.5",
}


async def test_a_fox_systems_details_are_filled_in_and_shown_before_saving(hass: HomeAssistant, watts) -> None:
    fox = "sensor." + add_fox(hass)
    result = await start_with_grid_only_dashboard(hass)
    details = result["data_schema"].schema["details"]
    assert details.options["collapsed"]
    assert {str(k): v for k in details.schema.schema if (v := k.description["suggested_value"])} == FOX_DETAILS
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"solar": fox + "pvpower", "separate": {}, "strings": {}, "daily": {}, "details": FOX_DETAILS},
    )
    shown = "**Your system**: export limit 3.68 kW, battery 34.56 kWh, inverter Fox ESS KH10.5, 10.5 kW"
    assert shown in result["description_placeholders"]["readings"]
    result = await save(hass, result)
    assert FOX_DETAILS.items() <= result["options"].items()


async def test_no_export_limit_is_not_suggested(hass: HomeAssistant, watts) -> None:
    limit = "number." + add_fox(hass) + "setting_exportlimit"
    for state in ("30000", "0", "unavailable"):
        hass.states.async_set(limit, state, {"unit_of_measurement": "W", "max": 30000})
        assert "export_limit" not in await async_suggest(hass), state


async def test_an_older_set_up_is_offered_the_details_once(hass: HomeAssistant, watts) -> None:
    solar = "sensor." + add_fox(hass) + "pvpower"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OWNER,
        data={"api_url": DEFAULT_API_URL, "session_token": TOKEN, "owner_id": OWNER},
        options={"solar": solar},
    )
    entry.add_to_hass(hass)

    async def offered():
        result = await hass.config_entries.options.async_init(entry.entry_id)
        fields = result["data_schema"].schema["details"].schema.schema
        return result, {str(k): v for k in fields if (v := k.description["suggested_value"])}

    result, details = await offered()
    assert details == FOX_DETAILS
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"solar": solar, **NO_SECTIONS})
    await save(hass, result, hass.config_entries.options)
    assert (await offered())[1] == {}, "left out on purpose"


async def test_a_fox_inverter_fills_in_the_whole_form(hass: HomeAssistant, watts) -> None:
    add_sensors(hass)
    hass.states.async_remove("sensor.pv_power")
    for name, unit in FOX.items():
        hass.states.async_set(f"sensor.predbat_fox_test1_{name}", "1", {"unit_of_measurement": unit})
    result = await start_with_grid_only_dashboard(hass)
    assert result["step_id"] == "sensors"
    fox = "sensor.predbat_fox_test1_"
    assert {k: v for k, v in described(result, "suggested_value").items() if v} == {
        "solar": fox + "pvpower",
        "grid_net": fox + "meterpower",
        "battery_net": fox + "invbatpower",
        "battery_soc": fox + "soc",
        "home": fox + "loadspower",
    }
    # Each string's sensor is filled in too, in a section that opens so it gets checked.
    strings = result["data_schema"].schema["strings"]
    assert not strings.options["collapsed"]
    assert {str(k): v for k in strings.schema.schema if (v := k.description["suggested_value"])} == {
        "pv1": fox + "pv1power"
    }
    daily = result["data_schema"].schema["daily"]
    assert daily.options["collapsed"]
    assert {str(k): k.description["suggested_value"] for k in daily.schema.schema} == {
        "solar_kwh": [fox + "pvenergytotal"],
        "grid_import_kwh": [fox + "gridconsumption"],
        "grid_export_kwh": [fox + "feedin"],
        "battery_charge_kwh": [fox + "chargeenergytotal"],
        "battery_discharge_kwh": [fox + "dischargeenergytotal"],
        "home_kwh": [fox + "loads"],
    }
    with patch("custom_components.watts_occurrin.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "solar": fox + "pvpower",
                "separate": {},
                "strings": {"pv1": fox + "pv1power"},
                "daily": {"solar_kwh": [fox + "pvenergytotal"]},
                "details": {},
            },
        )
    assert "**Strings**: PV1 1.00 kW" in result["description_placeholders"]["readings"]
    result = await save(hass, result)
    assert result["options"]["pv1"] == fox + "pv1power"
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"]["solar_kwh"] == [fox + "pvenergytotal"], "kept without its section, as the readers want it"


async def start_with_grid_only_dashboard(hass: HomeAssistant):
    manager = await async_get_manager(hass)
    await manager.async_update({**PREFS, "energy_sources": [PREFS["energy_sources"][1]]})
    result = await start(hass)
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})


NO_SECTIONS = {"separate": {}, "strings": {}, "daily": {}, "details": {}}


def described(result, what: str) -> dict:
    return {str(k): k.description[what] for k in result["data_schema"].schema if k.description}


async def test_a_dashboard_without_solar_falls_back_to_the_sensors_names(hass: HomeAssistant, watts) -> None:
    add_sensors(hass)
    hass.states.async_remove("sensor.pv_power")
    hass.states.async_set("sensor.inverter_pvpower", "0.0", {"unit_of_measurement": "kW", "device_class": "power"})
    hass.states.async_set("sensor.inverter_soc", "44", {"unit_of_measurement": "%"})
    hass.states.async_set("sensor.hall_humidity", "60", {"unit_of_measurement": "%", "device_class": "humidity"})
    result = await start_with_grid_only_dashboard(hass)
    assert result["step_id"] == "sensors"
    suggested = described(result, "suggested_value")
    assert suggested["solar"] == "sensor.inverter_pvpower"
    assert suggested["battery_soc"] == "sensor.inverter_soc"
    assert suggested["grid_net"] == "sensor.grid_power", "still from the dashboard"
    # A battery level with no device class can be chosen; a humidity can't.
    battery = result["data_schema"].schema["battery_soc"].config["include_entities"]
    assert sorted(battery) == ["sensor.bat_soc", "sensor.inverter_soc"]


async def test_with_nothing_to_suggest_the_step_says_how_to_find_solar(hass: HomeAssistant, watts) -> None:
    hass.states.async_set("sensor.roof", "1200", {"unit_of_measurement": "W"})
    result = await start_with_grid_only_dashboard(hass)
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "nothing_found"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "sensors"})
    assert result["step_id"] == "nothing_found", "looked again, still nothing"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "find_solar"})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "find_solar"
    with patch("custom_components.watts_occurrin.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"solar": "sensor.roof", **NO_SECTIONS}
        )
    result = await save(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"]["solar"] == "sensor.roof"


def test_the_energy_dashboard_comes_first_and_the_inverter_fills_its_gaps() -> None:
    inverter = {
        "solar": "sensor.pv",
        "grid_net": "sensor.meter",
        "grid_net_export_positive": True,
        "battery_soc": "sensor.soc",
        "solar_kwh": ["sensor.pv_kwh"],
        "grid_import_kwh": ["sensor.in_kwh"],
        "grid_export_kwh": ["sensor.out_kwh"],
    }
    # The dashboard's own live grid sensors stay, without the inverter's sign.
    dashboard = {"solar": "sensor.pv", "grid_import": "sensor.a", "grid_export": "sensor.b"}
    assert combine(dashboard, inverter) == {**dashboard, "battery_soc": "sensor.soc"}
    # It only has this inverter's kWh: use its power sensors.
    dashboard = {"solar": "sensor.pv_kwh", "grid_import": "sensor.in_kwh", "grid_export": "sensor.out_kwh"}
    assert combine(dashboard, inverter) == {
        "solar": "sensor.pv",
        "grid_net": "sensor.meter",
        "grid_net_export_positive": True,
        "battery_soc": "sensor.soc",
    }
    # Another inverter's solar: leave the dashboard alone.
    assert combine({"solar": "sensor.other"}, inverter) == {"solar": "sensor.other"}
    # No solar there: the inverter's own set, whole.
    assert combine({"grid_net": "sensor.smart_meter"}, inverter) == inverter


async def test_a_daily_total_home_assistant_miscounts_is_refused(hass: HomeAssistant, watts) -> None:
    add_sensors(hass)
    kwh = {"unit_of_measurement": "kWh"}
    hass.states.async_set("sensor.pv_energy_today", "3", {**kwh, "state_class": "total"})
    hass.states.async_set("sensor.pv_energy_daily", "3", {**kwh, "state_class": "total_increasing"})
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    chosen = {
        "solar": "sensor.pv_power",
        "separate": {},
        "strings": {},
        "daily": {"solar_kwh": ["sensor.pv_energy_today"]},
        "details": {},
    }
    result = await hass.config_entries.flow.async_configure(result["flow_id"], chosen)
    assert result["errors"] == {"base": "resets_daily"}
    chosen["daily"]["solar_kwh"] = ["sensor.pv_energy_daily"]
    with patch("custom_components.watts_occurrin.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], chosen)
    result = await save(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_the_check_page_says_what_the_sensors_read_and_can_go_back(hass: HomeAssistant, watts) -> None:
    for name, value, unit in (
        ("pv", "2100", "W"),
        ("grid", "-0.4", "kW"),
        ("bat", "1.25", "kW"),
        ("soc", "44", "%"),
        ("home", "unavailable", "W"),
        ("import_kwh", "10", "kWh"),
    ):
        hass.states.async_set(f"sensor.{name}", value, {"unit_of_measurement": unit})
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "find_solar"})
    chosen = {
        "solar": "sensor.pv",
        "grid_net": "sensor.grid",
        "battery_net": "sensor.bat",
        "battery_net_charge_positive": True,
        "battery_soc": "sensor.soc",
    }
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**chosen, **NO_SECTIONS})
    assert result["description_placeholders"]["readings"].splitlines() == [
        "- **Solar**: 2.10 kW",
        "- **Grid**: exporting 0.40 kW",
        "- **Battery**: charging 1.25 kW",
        "- **Battery level**: 44%",
        "- **Home**: 0.45 kW (worked out from the others)",
    ]
    hass.states.async_set("sensor.pv", "2500", {"unit_of_measurement": "W"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "check"})
    assert "**Solar**: 2.50 kW" in result["description_placeholders"]["readings"], "read again"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "change"})
    assert result["step_id"] == "sensors"
    assert described(result, "suggested_value")["battery_net"] == "sensor.bat", "as it was filled in"
    chosen = {
        "solar": "sensor.pv",
        "home": "sensor.home",
        "separate": {"grid_import": "sensor.import_kwh"},
        "strings": {},
        "daily": {},
        "details": {},
    }
    result = await hass.config_entries.flow.async_configure(result["flow_id"], chosen)
    assert result["description_placeholders"]["readings"].splitlines() == [
        "- **Solar**: 2.50 kW",
        "- **Grid**: worked out from a kWh counter, so it shows a few minutes after you save",
        "- **Home**: **no reading right now**",
    ]
    assert (await save(hass, result))["type"] is FlowResultType.CREATE_ENTRY


async def test_after_a_restart_it_waits_for_all_the_inverters_sensors(hass: HomeAssistant, watts, long_running) -> None:
    # Predbat's come back over some seconds, a minute and a half after Home Assistant starts.
    long_running.return_value = True
    fox = "sensor.predbat_fox_test1_"
    arrivals = iter([(), (), ("pvpower",), (), ("meterpower", "invbatpower"), ("soc",)])

    async def tick(_seconds: float) -> None:
        await asyncio.sleep(0)
        for name in next(arrivals, ()):
            hass.states.async_set(fox + name, "1", {"unit_of_measurement": FOX[name]})

    with patch("custom_components.watts_occurrin.config_flow.pause", side_effect=tick):
        result = await start_with_grid_only_dashboard(hass)
        assert result["type"] is FlowResultType.SHOW_PROGRESS and result["progress_action"] == "look"
        await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "sensors"
    suggested = described(result, "suggested_value")
    assert suggested["solar"] == fox + "pvpower" and suggested["battery_soc"] == fox + "soc"
    assert suggested["grid_net"] == fox + "meterpower" and suggested["battery_net"] == fox + "invbatpower"


async def test_after_a_restart_with_no_inverter_it_gives_up_waiting(hass: HomeAssistant, watts, long_running) -> None:
    long_running.return_value = True
    with patch("custom_components.watts_occurrin.config_flow.pause") as sleep:
        result = await start_with_grid_only_dashboard(hass)
        await hass.async_block_till_done()
    assert sleep.call_count == 60
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "nothing_found"


def test_just_started_is_told_from_the_oldest_state(hass: HomeAssistant) -> None:
    assert just_started(hass)
    hass.states.async_set("zone.home", "0", timestamp=(dt_util.utcnow() - timedelta(hours=1)).timestamp())
    hass.states.async_set("sensor.new", "0")
    assert not just_started(hass)


async def test_an_older_set_up_is_offered_the_string_sensors_once(hass: HomeAssistant, watts) -> None:
    prefix = "sensor." + add_fox(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OWNER,
        data={"api_url": DEFAULT_API_URL, "session_token": TOKEN, "owner_id": OWNER},
        options={"solar": prefix + "pvpower"},
        minor_version=2,
    )
    entry.add_to_hass(hass)

    async def offered():
        result = await hass.config_entries.options.async_init(entry.entry_id)
        schema = result["data_schema"].schema
        return result, {
            str(k): v
            for name in ("strings", "details")
            for k in schema[name].schema.schema
            if (v := k.description["suggested_value"])
        }

    result, fields = await offered()
    # The details were already seen at version 2, so only the strings are new.
    assert fields == {"pv1": prefix + "pv1power"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"solar": prefix + "pvpower", **NO_SECTIONS}
    )
    await save(hass, result, hass.config_entries.options)
    assert "pv1" not in entry.options
    assert (await offered())[1] == {}, "left out on purpose"
