"""Pairing with a connection code and choosing sensors."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.components.energy.data import async_get_manager
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.watts_occurrin.const import DEFAULT_API_URL, DOMAIN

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


def add_sensors(hass: HomeAssistant) -> None:
    for entity_id, unit, device_class in (
        ("sensor.pv_power", "W", "power"),
        ("sensor.grid_power", "W", "power"),
        ("sensor.bat_power", "W", "power"),
        ("sensor.bat_soc", "%", "battery"),
    ):
        hass.states.async_set(entity_id, "100", {"unit_of_measurement": unit, "device_class": device_class})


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
        {"solar": "sensor.pv_power", "grid_net": "sensor.grid_power", "grid_import": "sensor.pv_power"},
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
            },
        )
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
            {"solar": "sensor.pv_power", "battery_net": "sensor.bat_power", "battery_charge": "sensor.pv_power"},
        )
        assert result["errors"] == {"battery_net": "battery_both"}
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"solar": "sensor.pv_power", "battery_soc": "sensor.bat_soc"}
        )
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
