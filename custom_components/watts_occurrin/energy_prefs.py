"""Suggest sensors from the Home Assistant Energy dashboard's settings."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant

from .const import (
    CONF_BATTERY_CHARGE,
    CONF_BATTERY_DISCHARGE,
    CONF_BATTERY_NET,
    CONF_BATTERY_NET_CHARGE_POSITIVE,
    CONF_BATTERY_SOC,
    CONF_EXPORT_LIMIT,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_GRID_NET,
    CONF_GRID_NET_EXPORT_POSITIVE,
    CONF_HOME,
    CONF_KWH_BATTERY_CHARGE,
    CONF_KWH_BATTERY_DISCHARGE,
    CONF_KWH_GRID_EXPORT,
    CONF_KWH_GRID_IMPORT,
    CONF_KWH_SOLAR,
    CONF_SOLAR,
    ENERGY_OPTIONS,
)
from .details import read_value
from .inverters import BATTERY_OPTIONS, GRID_OPTIONS, all_sensors, guess


def _sensor(value: Any) -> str | None:
    """Only entity ids can be read live; external statistics (with a colon) can't."""
    return value if isinstance(value, str) and value.startswith("sensor.") else None


def _power(source: Mapping[str, Any]) -> dict[str, Any]:
    """A source's power sensors, from its original power_config where Home Assistant kept it.

    Home Assistant's convention for one signed sensor: positive is from the grid (import)
    or out of the battery (discharge).
    """
    config = source.get("power_config") or {}
    if _sensor(config.get("stat_rate_from")) or _sensor(config.get("stat_rate_to")):
        return {"from": _sensor(config.get("stat_rate_from")), "to": _sensor(config.get("stat_rate_to"))}
    if rate := _sensor(config.get("stat_rate_inverted")):
        return {"net": rate, "inverted": True}
    if rate := _sensor(config.get("stat_rate")) or _sensor(source.get("stat_rate")):
        return {"net": rate, "inverted": False}
    return {}


def suggest(prefs: Mapping[str, Any] | None) -> dict[str, Any]:
    """Default choices for the sensor form, from Energy dashboard preferences."""
    found: dict[str, Any] = {}
    if not prefs:
        return found
    for source in prefs.get("energy_sources") or []:
        kind = source.get("type")
        if kind == "solar" and CONF_SOLAR not in found:
            if sensor := _sensor(source.get("stat_rate")) or _sensor(source.get("stat_energy_from")):
                found[CONF_SOLAR] = sensor
        elif kind == "home" and CONF_HOME not in found:
            if sensor := _sensor(source.get("stat_rate")):
                found[CONF_HOME] = sensor
        elif kind == "grid" and not {CONF_GRID_NET, CONF_GRID_IMPORT, CONF_GRID_EXPORT} & found.keys():
            # Older layout: power under "power", energy under flow_from / flow_to.
            power = _power(source) or next((_power(p) for p in source.get("power") or [] if _power(p)), {})
            if power.get("net"):
                found[CONF_GRID_NET] = power["net"]
                found[CONF_GRID_NET_EXPORT_POSITIVE] = power["inverted"]
            elif power:
                found.update(
                    {k: v for k, v in ((CONF_GRID_IMPORT, power["from"]), (CONF_GRID_EXPORT, power["to"])) if v}
                )
            else:
                imported = _sensor(source.get("stat_energy_from")) or next(
                    (_sensor(f.get("stat_energy_from")) for f in source.get("flow_from") or []), None
                )
                exported = _sensor(source.get("stat_energy_to")) or next(
                    (_sensor(f.get("stat_energy_to")) for f in source.get("flow_to") or []), None
                )
                found.update({k: v for k, v in ((CONF_GRID_IMPORT, imported), (CONF_GRID_EXPORT, exported)) if v})
        elif kind == "battery" and not {CONF_BATTERY_NET, CONF_BATTERY_CHARGE, CONF_BATTERY_DISCHARGE} & found.keys():
            power = _power(source)
            if power.get("net"):
                found[CONF_BATTERY_NET] = power["net"]
                found[CONF_BATTERY_NET_CHARGE_POSITIVE] = power["inverted"]
            elif power:
                found.update(
                    {
                        k: v
                        for k, v in ((CONF_BATTERY_DISCHARGE, power["from"]), (CONF_BATTERY_CHARGE, power["to"]))
                        if v
                    }
                )
            else:
                found.update(
                    {
                        k: v
                        for k, v in (
                            (CONF_BATTERY_DISCHARGE, _sensor(source.get("stat_energy_from"))),
                            (CONF_BATTERY_CHARGE, _sensor(source.get("stat_energy_to"))),
                        )
                        if v
                    }
                )
            if soc := _sensor(source.get("stat_soc")):
                found[CONF_BATTERY_SOC] = soc
    return found


def energy_sensors(prefs: Mapping[str, Any] | None) -> dict[str, list[str]]:
    """Every kWh sensor in the Energy dashboard: all solar, grid tariffs and batteries, as they add up there.

    One that isn't a sensor (external statistics) can't be read through the day, so that whole total is left out.
    """
    found: dict[str, list[Any]] = {}

    def add(key: str, value: Any) -> None:
        if value:
            found.setdefault(key, []).append(value)

    for source in (prefs or {}).get("energy_sources") or []:
        kind = source.get("type")
        if kind == "solar":
            add(CONF_KWH_SOLAR, source.get("stat_energy_from"))
        elif kind == "battery":
            add(CONF_KWH_BATTERY_DISCHARGE, source.get("stat_energy_from"))
            add(CONF_KWH_BATTERY_CHARGE, source.get("stat_energy_to"))
        elif kind == "grid":
            for flow in (source, *(source.get("flow_from") or [])):
                add(CONF_KWH_GRID_IMPORT, flow.get("stat_energy_from"))
            for flow in (source, *(source.get("flow_to") or [])):
                add(CONF_KWH_GRID_EXPORT, flow.get("stat_energy_to"))
    return {key: list(dict.fromkeys(ids)) for key, ids in found.items() if all(_sensor(i) for i in ids)}


async def _async_preferences(hass: HomeAssistant) -> Mapping[str, Any] | None:
    """The Energy dashboard's settings, or None when it isn't set up."""
    try:
        from homeassistant.components.energy.data import async_get_manager  # noqa: PLC0415
    except ImportError:
        return None
    try:
        return (await async_get_manager(hass)).data
    except Exception:  # noqa: BLE001 - what the dashboard adds is best effort
        return None


_GROUPS = (
    (CONF_SOLAR,),
    (*GRID_OPTIONS, CONF_GRID_NET_EXPORT_POSITIVE),
    (*BATTERY_OPTIONS, CONF_BATTERY_NET_CHARGE_POSITIVE),
)


def combine(dashboard: Mapping[str, Any], inverter: Mapping[str, Any]) -> dict[str, Any]:
    """The Energy dashboard's choices first, then the inverter's own sensors for what it leaves out.

    Grid sensors stay together, and battery ones: never one's import with the other's export or sign.
    """
    if CONF_SOLAR not in dashboard:
        # One inverter's own sensors add up; the dashboard's grid may be a smart meter that reads at other times.
        first, second = dict(inverter), dict(dashboard)
    else:
        counters = {sensor for option in ENERGY_OPTIONS for sensor in inverter.get(option, ())}
        if dashboard[CONF_SOLAR] != inverter.get(CONF_SOLAR) and dashboard[CONF_SOLAR] not in counters:
            return dict(dashboard)
        # Its kWh are the dashboard's own already.
        first, second = dict(dashboard), {k: v for k, v in inverter.items() if k not in ENERGY_OPTIONS}
        for group in _GROUPS:
            # The dashboard may only have this inverter's kWh, where its power sensors are quicker.
            chosen = [first[option] for option in group if isinstance(first.get(option), str)]
            if chosen and counters.issuperset(chosen) and any(option in second for option in group):
                for option in group:
                    first.pop(option, None)
    for group in _GROUPS:
        if any(option in first for option in group):
            for option in group:
                second.pop(option, None)
    return {**second, **first}


async def async_suggest(hass: HomeAssistant) -> dict[str, Any]:
    """Suggestions from this Home Assistant's Energy dashboard, then from the sensors of inverters we know."""
    found = combine(suggest(await _async_preferences(hass)), guess(all_sensors(hass)))
    # No limit, or a limit of 0 that may just mean it isn't switched on, is for the owner to say.
    if (limit := found.get(CONF_EXPORT_LIMIT)) and not read_value(hass, CONF_EXPORT_LIMIT, limit)[0]:
        del found[CONF_EXPORT_LIMIT]
    return found


async def async_energy_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """The Energy dashboard's kWh sensors, if it is set up."""
    return energy_sensors(await _async_preferences(hass))
