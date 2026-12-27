"""Which sensors to read from the popular solar integrations, for when the Energy dashboard has no solar in it.

Each table follows that integration's own code or documentation. A sensor that reads both ways is only listed
where the integration or the inverter's maker says which way round it is; otherwise the owner picks it. Daily kWh
come from lifetime totals, or from counters that tell Home Assistant when they start again.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify

from .const import (
    CONF_BATTERY_CHARGE,
    CONF_BATTERY_DISCHARGE,
    CONF_BATTERY_NET,
    CONF_BATTERY_NET_CHARGE_POSITIVE,
    CONF_BATTERY_SIZE,
    CONF_BATTERY_SOC,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_GRID_NET,
    CONF_GRID_NET_EXPORT_POSITIVE,
    CONF_INVERTER_MAKE,
    CONF_INVERTER_MODEL,
    CONF_KWH_BATTERY_CHARGE,
    CONF_KWH_BATTERY_DISCHARGE,
    CONF_KWH_GRID_EXPORT,
    CONF_KWH_GRID_IMPORT,
    CONF_SOLAR,
    ENERGY_OPTIONS,
    PV_OPTIONS,
)
from .samples import ENERGY_UNITS, POWER_UNITS


@dataclass(frozen=True)
class Sensor:
    """A sensor as Home Assistant knows it."""

    entity_id: str
    unit: str | None
    platform: str | None = None
    entry_id: str | None = None
    # The integration's own names for it, which stay when the owner renames it or uses another language.
    keys: tuple[str, ...] = ()
    # The model of the device it belongs to.
    model: str | None = None

    @property
    def object_id(self) -> str:
        """The entity id without its domain."""
        return self.entity_id.split(".", 1)[1]

    @property
    def is_reading(self) -> bool:
        """A sensor, rather than a setting that can be changed."""
        return self.entity_id.startswith("sensor.")


@dataclass(frozen=True)
class Layout:
    """One integration's names: option -> the names its sensor may have."""

    names: Mapping[str, tuple[str, ...]]
    # The integrations it belongs to. Without any, sensors are matched by entity id alone.
    platforms: tuple[str, ...] = ()
    # The switches to turn on, where a sensor is the other way round from Home Assistant's.
    inverted: tuple[str, ...] = ()
    # The names of its export limit, battery size and inverter rating. These can be settings ("number") too.
    details: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    maker: str | None = None
    # The sensor whose device model is the inverter's, by name or option.
    model_from: str | None = None


def _names(**names: str) -> dict[str, tuple[str, ...]]:
    return {key: tuple(value.split()) for key, value in names.items()}


LAYOUTS: tuple[Layout, ...] = (
    # Fox ESS cloud names, which Predbat keeps. MeterPower is positive when importing, invBatPower when discharging.
    Layout(
        _names(
            solar="pvpower",
            grid_net="meterpower",
            battery_net="invbatpower",
            battery_soc="soc",
            home="loadspower",
            solar_kwh="pvenergytotal",
            grid_import_kwh="gridconsumption",
            grid_export_kwh="feedin",
            battery_charge_kwh="chargeenergytotal",
            battery_discharge_kwh="dischargeenergytotal",
            home_kwh="loads",
        ),
        details=_names(
            export_limit="setting_exportlimit", battery_size="battery_capacity", inverter_rating="inverter_capacity"
        ),
        maker="Fox ESS",
        model_from="info",
    ),
    # Fox ESS cloud (macxq/foxess-ha).
    Layout(
        _names(
            solar="pv_power",
            grid_import="grid_consumption_power",
            grid_export="feedin_power",
            battery_charge="bat_charge_power",
            battery_discharge="bat_discharge_power",
            battery_soc="bat_soc",
            home="load_power",
            solar_kwh="pvenergytotal",
            grid_import_kwh="grid_consumption",
            grid_export_kwh="feedin",
            battery_charge_kwh="bat_charge",
            battery_discharge_kwh="bat_discharge",
            home_kwh="load",
        ),
        ("foxess",),
        maker="Fox ESS",
    ),
    # Fox ESS Modbus (nathanmarlor/foxess_modbus). Its Grid CT is split into two already.
    Layout(
        _names(
            solar="pv_power_now",
            grid_import="grid_consumption",
            grid_export="feed_in",
            battery_charge="battery_charge",
            battery_discharge="battery_discharge",
            battery_soc="battery_soc",
            home="load_power",
            solar_kwh="solar_energy_total",
            grid_import_kwh="grid_consumption_energy_total",
            grid_export_kwh="feed_in_energy_total",
            battery_charge_kwh="battery_charge_total",
            battery_discharge_kwh="battery_discharge_total",
            home_kwh="load_power_total load_energy_total",
        ),
        ("foxess_modbus",),
        details=_names(export_limit="export_power_limit"),
        maker="Fox ESS",
        model_from="solar",
    ),
    # GivEnergy through GivTCP, which publishes over MQTT.
    Layout(
        _names(
            solar="pv_power",
            grid_import="import_power",
            grid_export="export_power",
            battery_charge="charge_power",
            battery_discharge="discharge_power",
            battery_soc="soc",
            home="load_power",
            solar_kwh="pv_energy_total_kwh",
            grid_import_kwh="import_energy_total_kwh",
            grid_export_kwh="export_energy_total_kwh",
            battery_charge_kwh="battery_charge_energy_total_kwh",
            battery_discharge_kwh="battery_discharge_energy_total_kwh",
            home_kwh="load_energy_total_kwh",
        ),
        details=_names(export_limit="export_power_limit", battery_size="battery_capacity_kwh"),
        maker="GivEnergy",
    ),
    # GivEnergy (cdpuk/givenergy-local). The grid is named for export; the battery is positive when discharging.
    Layout(
        _names(
            solar="p_pv",
            grid_net="p_grid_out",
            battery_net="p_battery",
            battery_soc="battery_percent",
            home="p_load_demand",
            solar_kwh="e_pv_total",
            grid_import_kwh="e_grid_in_total",
            grid_export_kwh="e_grid_out_total",
        ),
        ("givenergy_local",),
        (CONF_GRID_NET_EXPORT_POSITIVE,),
        maker="GivEnergy",
    ),
    # SolaX, Solis, Sofar, Growatt and others over Modbus (wills106/homeassistant-solax-modbus).
    Layout(
        _names(
            solar="pv_power_total",
            grid_import="grid_import",
            grid_export="grid_export",
            battery_net="battery_power_charge",
            battery_soc="battery_capacity battery_soc",
            home="house_load",
            solar_kwh="total_solar_energy",
            grid_import_kwh="grid_import_total",
            grid_export_kwh="grid_export_total",
            battery_charge_kwh="battery_input_energy_total",
            battery_discharge_kwh="battery_output_energy_total",
        ),
        ("solax_modbus",),
        (CONF_BATTERY_NET_CHARGE_POSITIVE,),
        details=_names(export_limit="export_control_user_limit", battery_size="battery_install_capacity"),
    ),
    # Huawei (wlcrs/huawei_solar). Huawei's Modbus document: the meter is positive when exporting, the battery
    # when charging.
    Layout(
        _names(
            solar="input_power",
            grid_net="power_meter_active_power",
            battery_net="storage_charge_discharge_power",
            battery_soc="storage_state_of_capacity",
            solar_kwh="total_dc_input_power",
            grid_import_kwh="grid_accumulated_energy",
            grid_export_kwh="grid_exported_energy",
            battery_charge_kwh="storage_total_charge",
            battery_discharge_kwh="storage_total_discharge",
        ),
        ("huawei_solar",),
        (CONF_GRID_NET_EXPORT_POSITIVE, CONF_BATTERY_NET_CHARGE_POSITIVE),
        details=_names(
            export_limit="emma_maximum_feed_grid_power_watt",
            battery_size="storage_rated_capacity",
            battery_max_power="storage_maximum_discharge_power",
            inverter_rating="rated_power",
        ),
        maker="Huawei",
        model_from="solar",
    ),
    # Sigenergy (TypQxQ/Sigenergy-Local-Modbus): the grid is positive when buying, the battery when charging.
    Layout(
        _names(
            solar="plant_photovoltaic_power",
            grid_net="plant_grid_sensor_active_power",
            battery_net="plant_ess_power",
            battery_soc="plant_ess_soc",
            home="plant_consumed_power",
            solar_kwh="plant_accumulated_pv_energy",
            grid_import_kwh="plant_accumulated_grid_import_energy",
            grid_export_kwh="plant_accumulated_grid_export_energy",
            battery_charge_kwh="plant_accumulated_battery_charge_energy",
            battery_discharge_kwh="plant_accumulated_battery_discharge_energy",
            home_kwh="plant_accumulated_consumed_energy",
        ),
        ("sigen",),
        (CONF_BATTERY_NET_CHARGE_POSITIVE,),
        details=_names(
            export_limit="plant_grid_point_maximum_export_limitation",
            battery_size="plant_ess_rated_energy_capacity",
            battery_max_power="plant_ess_rated_discharging_power",
            inverter_rating="inverter_rated_active_power",
        ),
        maker="Sigenergy",
    ),
    # Sungrow hybrids (mkaiser), as the integration and, by name alone, as its older YAML package.
    *(
        Layout(
            _names(
                solar="total_dc_power",
                grid_import="import_power",
                grid_export="export_power",
                battery_charge="battery_charging_power",
                battery_discharge="battery_discharging_power",
                battery_soc="battery_level",
                home="load_power",
                solar_kwh="total_pv_generation",
                grid_import_kwh="total_imported_energy",
                grid_export_kwh="total_exported_energy",
                battery_charge_kwh="total_battery_charge",
                battery_discharge_kwh="total_battery_discharge",
                home_kwh="total_consumed_energy",
            ),
            platforms,
            details=_names(battery_size="battery_capacity_high_precision", inverter_rating="inverter_rated_output"),
            maker="Sungrow",
        )
        for platforms in (("sungrow_modbus",), ())
    ),
    # Enphase: net consumption is positive from the grid, battery discharge when discharging.
    Layout(
        _names(
            solar="current_power_production",
            grid_net="net_consumption",
            battery_net="battery_discharge",
            battery_soc="aggregated_soc",
            home="current_power_consumption",
            solar_kwh="lifetime_production",
            grid_import_kwh="lifetime_net_consumption",
            grid_export_kwh="lifetime_net_production",
            battery_charge_kwh="lifetime_battery_charged",
            battery_discharge_kwh="lifetime_battery_discharged",
            home_kwh="lifetime_consumption",
        ),
        ("enphase_envoy",),
        details=_names(battery_size="aggregated_max_capacity"),
        maker="Enphase",
    ),
    # SolarEdge cloud: Home Assistant turns its sensors to importing and discharging positive.
    Layout(
        _names(
            solar="solar_power",
            grid_net="grid_power",
            battery_net="storage_power",
            battery_soc="storage_level",
            home="power_consumption",
        ),
        ("solaredge",),
        maker="SolarEdge",
    ),
    # SolarEdge Modbus Multi's system sensors, which it only makes where there is no battery.
    Layout(
        _names(solar="power_solar_generation", grid_import="power_grid_load", grid_export="power_pv_grid"),
        ("solaredge_modbus_multi",),
        details=_names(export_limit="site_limit"),
        maker="SolarEdge",
    ),
    # Tesla Powerwall on the local network: positive when importing and discharging.
    Layout(
        _names(
            solar="solar_instant_power",
            grid_net="site_instant_power",
            battery_net="battery_instant_power",
            battery_soc="charge",
            home="load_instant_power",
            solar_kwh="solar_export",
            grid_import_kwh="site_import",
            grid_export_kwh="site_export",
            battery_charge_kwh="battery_import",
            battery_discharge_kwh="battery_export",
            home_kwh="load_import",
        ),
        ("powerwall",),
        details=_names(battery_size="battery_capacity"),
        maker="Tesla",
    ),
    # Tesla through its cloud: the same signs. These kWh start again each day, and say so.
    Layout(
        _names(
            solar="solar_power",
            grid_net="grid_power",
            battery_net="battery_power",
            battery_soc="percentage_charged",
            home="load_power",
            solar_kwh="total_solar_generation",
            grid_import_kwh="grid_energy_imported",
            grid_export_kwh="total_grid_energy_exported",
            battery_charge_kwh="total_battery_charge",
            battery_discharge_kwh="total_battery_discharge",
            home_kwh="total_home_usage",
        ),
        ("tesla_fleet", "teslemetry", "tessie"),
        maker="Tesla",
    ),
    # GoodWe: the grid is positive when exporting, the battery when discharging.
    Layout(
        _names(
            solar="pv_power",
            grid_net="active_power",
            battery_net="battery_power",
            battery_soc="battery_state_of_charge",
            home="house_consumption",
            solar_kwh="total_pv_generation",
            grid_import_kwh="meter_total_energy_import",
            grid_export_kwh="meter_total_energy_export",
            battery_charge_kwh="total_battery_charge",
            battery_discharge_kwh="total_battery_discharge",
        ),
        ("goodwe",),
        (CONF_GRID_NET_EXPORT_POSITIVE,),
        details=_names(export_limit="grid_export_limit"),
        maker="GoodWe",
        model_from="solar",
    ),
    Layout(
        _names(
            solar="power_photovoltaics",
            grid_import="power_grid_import",
            grid_export="power_grid_export",
            battery_charge="power_battery_charge",
            battery_discharge="power_battery_discharge",
            battery_soc="state_of_charge",
            home="power_load_consumed",
            solar_kwh="energy_total_pv",
            battery_charge_kwh="storage_energy_charged_total",
            battery_discharge_kwh="storage_energy_discharged_total",
        ),
        ("fronius",),
        maker="Fronius",
    ),
    # Growatt's hybrids. The simpler models only report solar.
    Layout(
        _names(
            solar="mix_wattage_pv_all",
            grid_import="mix_import_from_grid",
            grid_export="mix_export_to_grid",
            battery_charge="mix_battery_charge",
            battery_discharge="mix_battery_discharge_kw mix_battery_discharge_w",
            battery_soc="mix_statement_of_charge",
            home="mix_load_consumption",
            solar_kwh="mix_solar_generation_lifetime",
            grid_import_kwh="mix_import_from_grid_lifetime",
            grid_export_kwh="mix_export_to_grid_lifetime",
            battery_charge_kwh="mix_battery_charge_lifetime",
            battery_discharge_kwh="mix_battery_discharge_lifetime",
            home_kwh="mix_load_consumption_lifetime",
        ),
        ("growatt_server",),
        maker="Growatt",
    ),
    Layout(
        _names(
            solar="tlx_internal_wattage",
            battery_soc="tlx_statement_of_charge",
            home="tlx_pac_to_local_load",
            solar_kwh="tlx_solar_generation_total",
            grid_import_kwh="tlx_import_from_grid_total",
            grid_export_kwh="tlx_export_to_grid_total",
            battery_charge_kwh="tlx_all_batteries_charge_total",
            battery_discharge_kwh="tlx_all_batteries_discharge_total",
        ),
        ("growatt_server",),
        maker="Growatt",
    ),
    Layout(
        _names(
            solar="pv_power",
            grid_import="metering_power_absorbed",
            grid_export="metering_power_supplied",
            battery_charge="battery_power_charge_total",
            battery_discharge="battery_power_discharge_total",
            battery_soc="battery_soc_total",
            solar_kwh="pv_gen_meter",
            grid_import_kwh="metering_total_absorbed",
            grid_export_kwh="metering_total_yield",
            battery_charge_kwh="battery_charge_total",
            battery_discharge_kwh="battery_discharge_total",
        ),
        ("sma",),
        maker="SMA",
    ),
    # Sunsynk cloud, and Deye, Sunsynk, Solis and Sofar through Solarman (davidrapan/ha-solarman). Neither says
    # which way round its grid and battery sensors are, so the owner picks those.
    Layout(
        _names(
            solar="solar_power",
            battery_soc="battery_state_of_charge",
            home="load_power",
            solar_kwh="solar_energy_total",
            grid_import_kwh="grid_import_total",
            grid_export_kwh="grid_export_total",
            battery_charge_kwh="battery_charge_total",
            battery_discharge_kwh="battery_discharge_total",
            home_kwh="load_energy_total",
        ),
        ("sunsynk",),
        maker="Sunsynk",
    ),
    Layout(
        _names(
            solar="pv_power",
            battery_soc="battery",
            home="load_power",
            solar_kwh="total_production",
            grid_import_kwh="total_energy_import",
            grid_export_kwh="total_energy_export",
            battery_charge_kwh="total_battery_charge",
            battery_discharge_kwh="total_battery_discharge",
            home_kwh="total_load_consumption",
        ),
        ("solarman",),
    ),
)

GRID_OPTIONS = (CONF_GRID_NET, CONF_GRID_IMPORT, CONF_GRID_EXPORT)
BATTERY_OPTIONS = (CONF_BATTERY_NET, CONF_BATTERY_CHARGE, CONF_BATTERY_DISCHARGE)
# Half of one of these would make the day's sums wrong, so it's both or neither.
_PAIRS = (
    (CONF_GRID_IMPORT, CONF_GRID_EXPORT),
    (CONF_BATTERY_CHARGE, CONF_BATTERY_DISCHARGE),
    (CONF_KWH_GRID_IMPORT, CONF_KWH_GRID_EXPORT),
    (CONF_KWH_BATTERY_CHARGE, CONF_KWH_BATTERY_DISCHARGE),
)

# How other integrations usually name what the panels make now, without each string's (pv1_power) or a forecast's.
_SOLAR_NAME = re.compile(
    r"(?<![a-z])(pv_?power|(total_)?(pv|solar|photovoltaics?)_(power|production|generation)(_total)?)$"
)
# How integrations name one string's power: Fox (pv1_power, pv1Power), SolaX and Solis (pv_power_1), GivTCP
# (pv_power_string_1), givenergy-local (p_pv1), GoodWe (ppv1) and Growatt (mix_wattage_pv_1, tlx_wattage_input_1).
_STRING_NAME = re.compile(
    r"(?<![a-z])(?:pv_?(\d)_?power|pv_power_(?:string_)?(\d)|p_?pv(\d)|mix_wattage_pv_(\d)|tlx_wattage_input_(\d))$"
)
_SOC_NAME = re.compile(r"(?<![a-z])(battery_)?(soc|state_of_charge|battery_level|battery_charge)$")


def _allowed(option: str) -> Iterable[str]:
    if option == CONF_BATTERY_SOC:
        return ("%",)
    return ENERGY_UNITS if option in ENERGY_OPTIONS or option == CONF_BATTERY_SIZE else POWER_UNITS


def _match(sensors: list[Sensor], option: str, names: tuple[str, ...]) -> Sensor | None:
    """The one sensor with this name: the integration's own name first, then how its ids end."""
    fits = [s for s in sensors if s.unit in _allowed(option)]
    for name in names:
        exact = [s for s in fits if name in s.keys]
        found = exact or [s for s in fits if any(k.endswith(f"_{name}") for k in (*s.keys, s.object_id))]
        if len(found) == 1:
            return found[0]
    return None


def _strings(group: list[Sensor]) -> dict[str, str]:
    """Each string's power sensor among one inverter's. A number two sensors claim is left for the owner."""
    found: dict[str, set[str]] = {}
    for sensor in group:
        if not sensor.is_reading or sensor.unit not in POWER_UNITS or "forecast" in sensor.object_id:
            continue
        for name in (*sensor.keys, sensor.object_id):
            if match := _STRING_NAME.search(name):
                option = f"pv{next(number for number in match.groups() if number)}"
                if option in PV_OPTIONS:
                    found.setdefault(option, set()).add(sensor.entity_id)
    return {option: next(iter(ids)) for option, ids in sorted(found.items()) if len(ids) == 1}


def _details(layout: Layout, group: list[Sensor], solar: Sensor | None) -> dict[str, Any]:
    """The system's details from one inverter's sensors and settings, a sensor first where it is both."""
    readings = [s for s in group if s.is_reading]
    settings = [s for s in group if not s.is_reading]
    found: dict[str, Any] = {}
    for option, names in layout.details.items():
        if sensor := _match(readings, option, names) or _match(settings, option, names):
            found[option] = sensor.entity_id
    if layout.maker:
        found[CONF_INVERTER_MAKE] = layout.maker
    if layout.model_from == CONF_SOLAR:
        model = solar.model if solar else None
    else:
        model = next((s.model for s in readings if s.object_id.endswith(f"_{layout.model_from}")), None)
    if model:
        # Fox ESS Modbus adds how it is wired: "H1 - AUX".
        found[CONF_INVERTER_MODEL] = model.split(" - ")[0].strip()
    return found


def _options(layout: Layout, matched: Mapping[str, Sensor | None]) -> dict[str, Any]:
    """The form's values for one inverter."""
    found: dict[str, Any] = {
        option: [sensor.entity_id] if option in ENERGY_OPTIONS else sensor.entity_id
        for option, sensor in matched.items()
        if sensor
    }
    for pair in _PAIRS:
        if not all(option in found for option in pair):
            for option in pair:
                found.pop(option, None)
    for switch, sensor in (
        (CONF_GRID_NET_EXPORT_POSITIVE, CONF_GRID_NET),
        (CONF_BATTERY_NET_CHARGE_POSITIVE, CONF_BATTERY_NET),
    ):
        if switch in layout.inverted and sensor in found:
            found[switch] = True
    return found


def _known(sensors: list[Sensor]) -> list[dict[str, Any]]:
    """The form's values for every inverter whose integration we know."""
    inverters: list[dict[str, Any]] = []
    tabled = {platform for layout in LAYOUTS for platform in layout.platforms}
    for layout in LAYOUTS:
        if layout.platforms:
            groups: dict[str | None, list[Sensor]] = {}
            for sensor in sensors:
                if sensor.platform in layout.platforms:
                    groups.setdefault(sensor.entry_id, []).append(sensor)
            for group in groups.values():
                readings = [s for s in group if s.is_reading]
                matched = {o: _match(readings, o, names) for o, names in layout.names.items()}
                found = _options(layout, matched)
                if CONF_SOLAR in found:
                    inverters.append({**found, **_strings(group), **_details(layout, group, matched[CONF_SOLAR])})
            continue
        # A platform with its own table is already looked at.
        untabled = [s for s in sensors if s.platform not in tabled]
        by_id = {s.object_id: s for s in untabled if s.is_reading}
        (name,) = layout.names[CONF_SOLAR]
        for object_id in by_id:
            if object_id != name and not object_id.endswith(f"_{name}"):
                continue
            prefix = object_id.removesuffix(name)
            found = _options(
                layout,
                {
                    option: sensor
                    for option, (each,) in layout.names.items()
                    if (sensor := by_id.get(prefix + each)) and sensor.unit in _allowed(option)
                },
            )
            # Names alone are less sure, so its grid sensors have to be there too.
            if CONF_SOLAR in found and any(option in found for option in GRID_OPTIONS):
                group = [s for s in untabled if s.object_id.startswith(prefix)]
                inverters.append({**found, **_strings(group), **_details(layout, group, by_id[object_id])})
    return inverters


def guess(sensors: Iterable[Sensor]) -> dict[str, Any]:
    """The form's values from what this Home Assistant has, or nothing when it isn't clear which is right.

    Two inverters can't be told from one inverter in two integrations, so then the owner has to say.
    """
    sensors = list(sensors)
    if inverters := _known(sensors):
        return inverters[0] if len(inverters) == 1 else {}
    solar = [
        s
        for s in sensors
        if s.is_reading and s.unit in POWER_UNITS and "forecast" not in s.object_id and _SOLAR_NAME.search(s.object_id)
    ]
    if len(solar) != 1:
        return {}
    found: dict[str, Any] = {CONF_SOLAR: solar[0].entity_id}
    # The battery on the same device, not a phone's or a car's.
    if device := _SOLAR_NAME.sub("", solar[0].object_id):
        levels = [
            s.entity_id
            for s in sensors
            if s.is_reading
            and s.unit == "%"
            and s.object_id.startswith(device)
            and _SOC_NAME.fullmatch(s.object_id.removeprefix(device))
        ]
        if len(levels) == 1:
            found[CONF_BATTERY_SOC] = levels[0]
        found.update(_strings([s for s in sensors if s.object_id.startswith(device)]))
    return found


def all_sensors(hass: HomeAssistant) -> list[Sensor]:
    """Every sensor and number setting that is running, with the names its integration gave it."""
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    sensors = []
    for state in hass.states.async_all(("sensor", "number")):
        entry = registry.async_get(state.entity_id)
        device = devices.async_get(entry.device_id) if entry and entry.device_id else None
        names = (entry.translation_key, entry.original_name, str(entry.unique_id)) if entry else ()
        sensors.append(
            Sensor(
                state.entity_id,
                state.attributes.get("unit_of_measurement"),
                entry.platform if entry else None,
                entry.config_entry_id if entry else None,
                tuple(slugify(name) for name in names if name),
                # Predbat has no device, and says the inverter's model on a sensor.
                device.model if device else state.attributes.get("deviceType"),
            )
        )
    return sensors
