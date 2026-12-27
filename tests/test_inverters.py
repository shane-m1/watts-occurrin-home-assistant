"""Finding an inverter's sensors by what its integration calls them."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.watts_occurrin.const import ENERGY_OPTIONS, ENTITY_OPTIONS
from custom_components.watts_occurrin.inverters import GRID_OPTIONS, LAYOUTS, Sensor, all_sensors, guess


def by_name(*sensors: tuple[str, str]) -> list[Sensor]:
    return [Sensor(f"sensor.{name}", unit) for name, unit in sensors]


def unit_of(option: str) -> str:
    return "%" if option == "battery_soc" else "kWh" if option in ENERGY_OPTIONS else "W"


def inverter(layout, prefix: str = "x1", entry_id: str = "one") -> list[Sensor]:
    platform = layout.platforms[0] if layout.platforms else None
    return [
        Sensor(f"sensor.{prefix}_{names[0]}", unit_of(option), platform, entry_id if platform else None)
        for option, names in layout.names.items()
    ]


def test_every_known_inverter_is_found_whole() -> None:
    for layout in LAYOUTS:
        assert set(layout.names) <= {*ENTITY_OPTIONS, *ENERGY_OPTIONS}
        sensors = inverter(layout)
        expected = {
            option: [sensor.entity_id] if option in ENERGY_OPTIONS else sensor.entity_id
            for option, sensor in zip(layout.names, sensors, strict=True)
        }
        other = by_name(("phone_battery_level", "%"), ("tv_power", "W"), ("pv_forecast_power", "W"))
        # The Sungrow YAML package shares its names with the integration, so it must not count twice.
        make = {"inverter_make": layout.maker} if layout.maker else {}
        assert guess([*sensors, *other]) == {**expected, **dict.fromkeys(layout.inverted, True), **make}, layout
        # A sign is only claimed for a sensor that is there.
        assert not layout.inverted or {"grid_net", "battery_net"} & layout.names.keys()


def test_every_known_inverters_details_are_found() -> None:
    for layout in LAYOUTS:
        assert set(layout.details) <= {"export_limit", "battery_size", "battery_max_power", "inverter_rating"}
        platform, entry_id = (layout.platforms[0], "one") if layout.platforms else (None, None)
        for domain in ("sensor", "number"):
            details = [
                Sensor(f"{domain}.x1_{names[0]}", "kWh" if option == "battery_size" else "W", platform, entry_id)
                for option, names in layout.details.items()
            ]
            found = guess([*inverter(layout), *details])
            assert [found[option] for option in layout.details] == [sensor.entity_id for sensor in details], layout


def test_two_inverters_are_left_to_the_owner() -> None:
    for layout in LAYOUTS:
        assert guess([*inverter(layout), *inverter(layout, "x2", "two")]) == {}


def test_half_a_pair_is_left_out() -> None:
    fronius = next(layout for layout in LAYOUTS if layout.platforms == ("fronius",))
    sensors = [s for s in inverter(fronius) if not s.entity_id.endswith("power_grid_export")]
    assert not {*GRID_OPTIONS} & guess(sensors).keys()


async def test_an_integrations_own_names_survive_renaming_and_translation(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain="huawei_solar")
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    for name, key, unit in (
        ("dach", "input_power", "W"),
        ("zaehler_wirkleistung", "power_meter_active_power", "W"),
        ("leistung", "active_power", "W"),
        ("speicher", "storage_charge_discharge_power", "W"),
        ("speicher_stand", "storage_state_of_capacity", "%"),
    ):
        registry.async_get_or_create(
            "sensor",
            "huawei_solar",
            f"SN1_{key}",
            suggested_object_id=name,
            config_entry=entry,
            translation_key=key,
        )
        hass.states.async_set(f"sensor.{name}", "1", {"unit_of_measurement": unit})
    assert guess(all_sensors(hass)) == {
        "solar": "sensor.dach",
        "grid_net": "sensor.zaehler_wirkleistung",
        "grid_net_export_positive": True,
        "battery_net": "sensor.speicher",
        "battery_net_charge_positive": True,
        "battery_soc": "sensor.speicher_stand",
        "inverter_make": "Huawei",
    }


def test_an_unknown_make_gets_solar_and_its_battery_only_when_one_fits() -> None:
    inverter = by_name(
        ("inverter_abc123_pvpower", "kW"),
        ("inverter_abc123_pv1power", "kW"),
        ("inverter_abc123_generationpower", "kW"),
        ("inverter_abc123_soc", "%"),
        ("car_battery_level", "%"),
        ("pv_power_forecast_solar_power", "W"),
    )
    assert guess(inverter) == {
        "solar": "sensor.inverter_abc123_pvpower",
        "battery_soc": "sensor.inverter_abc123_soc",
        "pv1": "sensor.inverter_abc123_pv1power",
    }
    assert guess([*inverter, *by_name(("roof_solar_power", "W"))]) == {}, "two that fit: the owner has to say"
    assert guess(by_name(("solar_power", "W"), ("battery_level", "%"))) == {"solar": "sensor.solar_power"}
    assert guess(by_name(("solar_power", "kWh"), ("power", "W"))) == {}


@pytest.mark.parametrize(
    ("platform", "names"),
    [
        ("foxess", ("pv1power", "pv2power")),
        ("foxess_modbus", ("pv1_power", "pv2_power")),
        ("solax_modbus", ("pv_power_1", "pv_power_2")),
        ("goodwe", ("ppv1", "ppv2")),
        ("growatt_server", ("mix_wattage_pv_1", "mix_wattage_pv_2")),
        ("growatt_server", ("tlx_wattage_input_1", "tlx_wattage_input_2")),
        ("solarman", ("pv1_power", "pv2_power")),
        ("givenergy_local", ("p_pv1", "p_pv2")),
    ],
)
def test_each_strings_power_is_found_on_the_same_inverter(platform: str, names: tuple[str, str]) -> None:
    solar = names[0]
    # Growatt has a table for each kind of inverter.
    kind = solar.split("_")[0]
    layout = next(
        layout
        for layout in LAYOUTS
        if platform in layout.platforms and (platform != "growatt_server" or layout.names["solar"][0].startswith(kind))
    )
    strings = [Sensor(f"sensor.x1_{name}", "W", platform, "one") for name in names]
    # Its energy total, and another inverter's strings, are not this one's strings.
    others = [
        Sensor(f"sensor.x1_{names[0]}_total", "kWh", platform, "one"),
        Sensor("sensor.y1_pv3_power", "W", "other", "two"),
    ]
    found = guess([*inverter(layout), *strings, *others])
    assert [found.get("pv1"), found.get("pv2"), found.get("pv3")] == [*(s.entity_id for s in strings), None]


def test_a_string_two_sensors_claim_is_left_to_the_owner() -> None:
    layout = next(layout for layout in LAYOUTS if layout.platforms == ("foxess_modbus",))
    twice = [Sensor(f"sensor.{name}", "W", "foxess_modbus", "one") for name in ("x1_pv1_power", "x2_pv1_power")]
    assert "pv1" not in guess([*inverter(layout), *twice])
