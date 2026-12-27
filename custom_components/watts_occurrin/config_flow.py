"""Config flow: pair with a connection code from the app, then pick sensors."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .api import WattsClient, WattsConnectionError, WattsError
from .const import (
    APP_URL,
    CONF_API_URL,
    CONF_BATTERY_CHARGE,
    CONF_BATTERY_DISCHARGE,
    CONF_BATTERY_MAX_POWER,
    CONF_BATTERY_NET,
    CONF_BATTERY_NET_CHARGE_POSITIVE,
    CONF_BATTERY_SIZE,
    CONF_BATTERY_SOC,
    CONF_CODE,
    CONF_EXPORT_LIMIT,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_GRID_NET,
    CONF_GRID_NET_EXPORT_POSITIVE,
    CONF_HOME,
    CONF_INVERTER_MAKE,
    CONF_INVERTER_MODEL,
    CONF_INVERTER_RATING,
    CONF_KWH_BATTERY_CHARGE,
    CONF_KWH_BATTERY_DISCHARGE,
    CONF_KWH_GRID_EXPORT,
    CONF_KWH_GRID_IMPORT,
    CONF_KWH_HOME,
    CONF_KWH_SOLAR,
    CONF_OWNER_ID,
    CONF_SESSION_TOKEN,
    CONF_SOLAR,
    DEFAULT_API_URL,
    DETAIL_OPTIONS,
    DOMAIN,
    ENERGY_OPTIONS,
    NAME,
    PV_OPTIONS,
)
from .energy_prefs import async_suggest
from .preview import async_preview
from .samples import ENERGY_UNITS, POWER_UNITS

# The units each kind of field can read. Sensors are listed by unit, because plenty have no device class.
POWER = tuple(POWER_UNITS)
ENERGY = tuple(ENERGY_UNITS)
POWER_OR_ENERGY = POWER + ENERGY
BATTERY = ("%",)
TOGGLE = selector.BooleanSelector()
TEXT = selector.TextSelector()


@dataclass(frozen=True)
class Setting:
    """A field for one value that seldom changes, from a sensor or a number setting in these units."""

    units: tuple[str, ...]


DAILY_NAME = re.compile(r"(?<![a-z])(today|daily|day)(?![a-z])")

# (option, what it reads), in the order the form shows them: what most people need, then two closed sections.
MAIN_FIELDS: tuple[tuple[str, Any], ...] = (
    (CONF_SOLAR, POWER_OR_ENERGY),
    (CONF_GRID_NET, POWER),
    (CONF_GRID_NET_EXPORT_POSITIVE, TOGGLE),
    (CONF_BATTERY_NET, POWER),
    (CONF_BATTERY_NET_CHARGE_POSITIVE, TOGGLE),
    (CONF_BATTERY_SOC, BATTERY),
    (CONF_HOME, POWER_OR_ENERGY),
)
SECTIONS: dict[str, tuple[tuple[str, Any], ...]] = {
    "separate": (
        (CONF_GRID_IMPORT, POWER_OR_ENERGY),
        (CONF_GRID_EXPORT, POWER_OR_ENERGY),
        (CONF_BATTERY_CHARGE, POWER_OR_ENERGY),
        (CONF_BATTERY_DISCHARGE, POWER_OR_ENERGY),
    ),
    "strings": tuple((option, POWER) for option in PV_OPTIONS),
    "daily": (
        (CONF_KWH_SOLAR, ENERGY),
        (CONF_KWH_GRID_IMPORT, ENERGY),
        (CONF_KWH_GRID_EXPORT, ENERGY),
        (CONF_KWH_BATTERY_CHARGE, ENERGY),
        (CONF_KWH_BATTERY_DISCHARGE, ENERGY),
        (CONF_KWH_HOME, ENERGY),
    ),
    "details": (
        (CONF_EXPORT_LIMIT, Setting(POWER)),
        (CONF_BATTERY_SIZE, Setting(ENERGY)),
        (CONF_BATTERY_MAX_POWER, Setting(POWER)),
        (CONF_INVERTER_MAKE, TEXT),
        (CONF_INVERTER_MODEL, TEXT),
        (CONF_INVERTER_RATING, Setting(POWER)),
    ),
}


def sensor_selector(hass: HomeAssistant, units: tuple[str, ...], chosen: list[str]) -> selector.EntitySelector:
    """A list of the sensors in these units, and any already chosen (one that is starting up has no unit yet).

    A percentage only counts as a battery's if it isn't marked as something else's.
    """
    return selector.EntitySelector(
        selector.EntitySelectorConfig(
            include_entities=[
                state.entity_id
                for state in hass.states.async_all("sensor")
                if state.entity_id in chosen
                or (
                    state.attributes.get("unit_of_measurement") in units
                    and (units != BATTERY or state.attributes.get("device_class") in (None, "battery"))
                )
            ],
            multiple=units == ENERGY,
        )
    )


def setting_selector(hass: HomeAssistant, units: tuple[str, ...], chosen: str | None) -> selector.EntitySelector:
    """A list of the sensors and number settings in these units, and the one already chosen."""
    return selector.EntitySelector(
        selector.EntitySelectorConfig(
            include_entities=[
                state.entity_id
                for state in hass.states.async_all(("sensor", "number"))
                if state.entity_id == chosen or state.attributes.get("unit_of_measurement") in units
            ]
        )
    )


def _fields(hass: HomeAssistant, fields: tuple[tuple[str, Any], ...], values: Mapping[str, Any]) -> vol.Schema:
    """Some of the form's fields, pre-filled with values that still exist."""
    schema: dict[Any, Any] = {}
    for key, units in fields:
        value = values.get(key)
        if units is TOGGLE:
            schema[vol.Optional(key, default=bool(value))] = TOGGLE
            continue
        if units is TEXT:
            schema[vol.Optional(key, description={"suggested_value": value})] = TEXT
            continue
        if units is ENERGY:
            value = [sensor for sensor in value or [] if hass.states.get(sensor)]
        elif value and hass.states.get(value) is None:
            value = None
        if isinstance(units, Setting):
            schema[vol.Optional(key, description={"suggested_value": value})] = setting_selector(
                hass, units.units, value
            )
            continue
        marker = vol.Required if key == CONF_SOLAR else vol.Optional
        chosen = value if isinstance(value, list) else [value]
        schema[marker(key, description={"suggested_value": value})] = sensor_selector(hass, units, chosen)
    return vol.Schema(schema)


def sensor_schema(hass: HomeAssistant, values: Mapping[str, Any]) -> vol.Schema:
    """The sensor form. The sections for separate and string sensors open by themselves when they have any."""
    schema = dict(_fields(hass, MAIN_FIELDS, values).schema)
    for name, fields in SECTIONS.items():
        is_open = name in ("separate", "strings") and any(values.get(key) for key, _ in fields)
        schema[vol.Required(name)] = section(_fields(hass, fields, values), {"collapsed": not is_open})
    return vol.Schema(schema)


def flatten(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """The form's answers without its sections, as the options are kept."""
    values = {key: value for key, value in user_input.items() if key not in SECTIONS}
    for name in SECTIONS:
        values.update(user_input.get(name) or {})
    return values


def loses_days(hass: HomeAssistant, entity_id: str) -> bool:
    """A kWh sensor that starts again each day without telling Home Assistant, whose statistics then go wrong.

    A plain "total" that drops counts as energy taken away; a "total_increasing" or a last_reset is understood.
    """
    state = hass.states.get(entity_id)
    return bool(
        state
        and state.attributes.get("state_class") == "total"
        and not state.attributes.get("last_reset")
        and DAILY_NAME.search(entity_id)
    )


def validate_sensors(hass: HomeAssistant, values: Mapping[str, Any]) -> dict[str, str]:
    """Errors for impossible combinations."""
    errors: dict[str, str] = {}
    if not values.get(CONF_SOLAR):
        errors[CONF_SOLAR] = "solar_required"
    if values.get(CONF_GRID_NET) and (values.get(CONF_GRID_IMPORT) or values.get(CONF_GRID_EXPORT)):
        errors[CONF_GRID_NET] = "grid_both"
    if values.get(CONF_BATTERY_NET) and (values.get(CONF_BATTERY_CHARGE) or values.get(CONF_BATTERY_DISCHARGE)):
        errors[CONF_BATTERY_NET] = "battery_both"
    if any(loses_days(hass, sensor) for key in ENERGY_OPTIONS for sensor in values.get(key) or []):
        # A field inside a section can't show its own error.
        errors["base"] = "resets_daily"
    return errors


# Some sensors only come back a minute or two after a restart (Predbat's, or anything over MQTT), and installing
# this integration takes one.
JUST_STARTED = timedelta(minutes=5)
LOOK_EVERY_SECONDS = 2
LOOK_FOR_SECONDS = 120
# One inverter's sensors come back a few at a time: this long with nothing new means they are all here.
SETTLED_SECONDS = 16


def just_started(hass: HomeAssistant) -> bool:
    """Whether Home Assistant itself started a moment ago: every state is as old as that at most."""
    oldest = min((state.last_changed for state in hass.states.async_all()), default=None)
    return oldest is None or dt_util.utcnow() - oldest < JUST_STARTED


async def pause(seconds: float) -> None:
    """Its own name, so tests can skip the wait."""
    await asyncio.sleep(seconds)


async def wait_for_sensors(hass: HomeAssistant, show: Callable[[float], None]) -> None:
    """Until there is a solar sensor to suggest and the suggestions stop growing, or it has taken too long."""
    found: dict[str, Any] = {}
    steady = 0
    for waited in range(LOOK_EVERY_SECONDS, LOOK_FOR_SECONDS + 1, LOOK_EVERY_SECONDS):
        await pause(LOOK_EVERY_SECONDS)
        show(waited / LOOK_FOR_SECONDS)
        latest = await async_suggest(hass)
        steady = steady + LOOK_EVERY_SECONDS if latest == found else 0
        found = latest
        if found.get(CONF_SOLAR) and steady >= SETTLED_SECONDS:
            return


def is_safe_address(api_url: str) -> bool:
    """HTTPS, or plain HTTP to this machine for development: the session token goes there."""
    url = urlsplit(api_url)
    return url.scheme == "https" or (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"))


def clean(values: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only chosen sensors and the switches."""
    return {k: v for k, v in values.items() if v or isinstance(v, bool)}


async def pair(hass: HomeAssistant, api_url: str, code: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Swap the code for a session and check the account is ready. Raises FlowError."""
    client = WattsClient(async_get_clientsession(hass), api_url)
    try:
        session = await client.pair(code.strip())
        status = await client.status()
    except WattsConnectionError as error:
        raise FlowError("cannot_connect") from error
    except WattsError as error:
        if error.code == "too_many_attempts":
            raise FlowError("too_many_attempts") from error
        raise FlowError("invalid_code" if error.status == 400 else "unknown") from error
    if not status.get("profile"):
        raise FlowError("profile_required")
    connection = status.get("connection")
    if connection and connection.get("vendor") != "homeassistant":
        raise FlowError("already_connected")
    try:
        await client.link()
    except WattsError as error:
        raise FlowError(
            {"hub_exclusive": "already_connected"}.get(error.code, error.code)
            if error.code in ("already_connected", "hub_exclusive", "profile_required")
            else "cannot_connect"
        ) from error
    return session, status


class FlowError(Exception):
    """A form error key."""


class SensorSteps:
    """Choosing sensors, then checking what they say, the same when adding and when changing."""

    hass: HomeAssistant
    _chosen: dict[str, Any]

    async def _async_choose(
        self, step_id: str, user_input: Mapping[str, Any] | None, values: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Show the sensor form, or go on to check a good answer."""
        errors: dict[str, str] = {}
        if user_input is not None:
            values = flatten(user_input)
            errors = validate_sensors(self.hass, values)
            if not errors:
                self._chosen = clean(values)
                return await self.async_step_check()
        return self.async_show_form(step_id=step_id, data_schema=sensor_schema(self.hass, values), errors=errors)

    async def async_step_check(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show what the chosen sensors say now. Choosing this step again reads them again."""
        return self.async_show_menu(
            step_id="check",
            menu_options=["save", "change", "check"],
            description_placeholders={"readings": await async_preview(self.hass, self._chosen)},
        )


class WattsConfigFlow(SensorSteps, ConfigFlow, domain=DOMAIN):
    """Add Watts Occurrin’."""

    VERSION = 1
    # 2: the owner has seen the system details, so an empty one is their choice. 3: the same for the string sensors.
    MINOR_VERSION = 3

    def __init__(self) -> None:
        """Start empty."""
        self._data: dict[str, Any] = {}
        self._title = NAME
        self._looking: asyncio.Task[None] | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Change sensors later."""
        return WattsOptionsFlow()

    def _code_schema(self) -> vol.Schema:
        fields: dict[Any, Any] = {vol.Required(CONF_CODE): str}
        if self.show_advanced_options:
            fields[vol.Optional(CONF_API_URL, default=DEFAULT_API_URL)] = str
        return vol.Schema(fields)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the connection code shown under My system in the app."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_url = user_input.get(CONF_API_URL, DEFAULT_API_URL).rstrip("/")
            try:
                if not is_safe_address(api_url):
                    raise FlowError("insecure_address")
                session, status = await pair(self.hass, api_url, user_input[CONF_CODE])
            except FlowError as error:
                errors["base"] = str(error)
            else:
                await self.async_set_unique_id(session["ownerId"])
                self._abort_if_unique_id_configured()
                self._data = {
                    CONF_API_URL: api_url,
                    CONF_SESSION_TOKEN: session["sessionToken"],
                    CONF_OWNER_ID: session["ownerId"],
                }
                self._title = (status.get("profile") or {}).get("displayName") or NAME
                return await self.async_step_look()
        return self.async_show_form(
            step_id="user",
            data_schema=self._code_schema(),
            errors=errors,
            description_placeholders={"app_url": APP_URL},
        )

    async def async_step_look(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Give sensors time to come back when Home Assistant has only just started."""
        if self._looking is None:
            if not just_started(self.hass):
                return await self.async_step_sensors()
            self._looking = self.hass.async_create_task(
                wait_for_sensors(self.hass, self.async_update_progress), "watts_occurrin look"
            )
        if not self._looking.done():
            return self.async_show_progress(step_id="look", progress_action="look", progress_task=self._looking)
        self._looking = None
        return self.async_show_progress_done(next_step_id="sensors")

    async def async_step_sensors(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the sensors to share, suggested from the Energy dashboard and the inverter."""
        if user_input is not None:
            return await self._async_choose("sensors", user_input, {})
        values = await async_suggest(self.hass)
        if not values.get(CONF_SOLAR):
            return await self.async_step_nothing_found()
        return await self._async_choose("sensors", None, values)

    async def async_step_nothing_found(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Look again, or choose without suggestions."""
        return self.async_show_menu(step_id="nothing_found", menu_options=["sensors", "find_solar"])

    async def async_step_find_solar(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The same form, with help for finding the solar sensor."""
        values = {} if user_input is not None else await async_suggest(self.hass)
        return await self._async_choose("find_solar", user_input, values)

    async def async_step_change(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Back to the form, as it was filled in."""
        return await self._async_choose("sensors", None, self._chosen)

    async def async_step_save(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Everything looked right."""
        return self.async_create_entry(title=self._title, data=self._data, options=self._chosen)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The session was revoked or expired."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for a new connection code."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                session, _ = await pair(self.hass, entry.data.get(CONF_API_URL, DEFAULT_API_URL), user_input[CONF_CODE])
            except FlowError as error:
                errors["base"] = str(error)
            else:
                if session["ownerId"] != entry.unique_id:
                    errors["base"] = "wrong_account"
                else:
                    return self.async_update_reload_and_abort(
                        entry, data_updates={CONF_SESSION_TOKEN: session["sessionToken"]}
                    )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_CODE): str}),
            errors=errors,
            description_placeholders={"app_url": APP_URL},
        )


class WattsOptionsFlow(SensorSteps, OptionsFlow):
    """Change which sensors are shared."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The same sensor form, filled in with the current choices."""
        values = self.config_entry.options
        version = self.config_entry.minor_version
        if user_input is None and version < WattsConfigFlow.MINOR_VERSION:
            # Set up before there were these fields: fill them in for the owner to check.
            found = await async_suggest(self.hass)
            if found.get(CONF_SOLAR) == values.get(CONF_SOLAR):
                added = (*(DETAIL_OPTIONS if version < 2 else ()), *PV_OPTIONS)
                values = {**{key: found[key] for key in added if key in found}, **values}
        return await self._async_choose("init", user_input, values)

    async def async_step_change(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Back to the form, as it was filled in."""
        return await self._async_choose("init", None, self._chosen)

    async def async_step_save(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Everything looked right."""
        self.hass.config_entries.async_update_entry(self.config_entry, minor_version=WattsConfigFlow.MINOR_VERSION)
        return self.async_create_entry(data=self._chosen)
