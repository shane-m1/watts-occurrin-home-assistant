"""Config flow: pair with a connection code from the app, then pick sensors."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import WattsClient, WattsConnectionError, WattsError
from .const import (
    APP_URL,
    CONF_API_URL,
    CONF_BATTERY_CHARGE,
    CONF_BATTERY_DISCHARGE,
    CONF_BATTERY_NET,
    CONF_BATTERY_NET_CHARGE_POSITIVE,
    CONF_BATTERY_SOC,
    CONF_CODE,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_GRID_NET,
    CONF_GRID_NET_EXPORT_POSITIVE,
    CONF_HOME,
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
    DOMAIN,
    NAME,
)
from .energy_prefs import async_suggest

POWER_OR_ENERGY = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor", device_class=["power", "energy"])
)
POWER = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor", device_class="power"))
BATTERY = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor", device_class="battery"))
ENERGY = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor", device_class="energy", multiple=True))
TOGGLE = selector.BooleanSelector()

# (option, selector) in the order the form shows them.
SENSOR_FIELDS: tuple[tuple[str, Any], ...] = (
    (CONF_SOLAR, POWER_OR_ENERGY),
    (CONF_HOME, POWER_OR_ENERGY),
    (CONF_GRID_NET, POWER),
    (CONF_GRID_NET_EXPORT_POSITIVE, TOGGLE),
    (CONF_GRID_IMPORT, POWER_OR_ENERGY),
    (CONF_GRID_EXPORT, POWER_OR_ENERGY),
    (CONF_BATTERY_NET, POWER),
    (CONF_BATTERY_NET_CHARGE_POSITIVE, TOGGLE),
    (CONF_BATTERY_CHARGE, POWER_OR_ENERGY),
    (CONF_BATTERY_DISCHARGE, POWER_OR_ENERGY),
    (CONF_BATTERY_SOC, BATTERY),
    (CONF_KWH_SOLAR, ENERGY),
    (CONF_KWH_GRID_IMPORT, ENERGY),
    (CONF_KWH_GRID_EXPORT, ENERGY),
    (CONF_KWH_BATTERY_CHARGE, ENERGY),
    (CONF_KWH_BATTERY_DISCHARGE, ENERGY),
    (CONF_KWH_HOME, ENERGY),
)


def sensor_schema(hass: HomeAssistant, values: Mapping[str, Any]) -> vol.Schema:
    """The sensor form, pre-filled with values that still exist."""
    fields: dict[Any, Any] = {}
    for key, field in SENSOR_FIELDS:
        value = values.get(key)
        if field is TOGGLE:
            fields[vol.Optional(key, default=bool(value))] = field
            continue
        if field is ENERGY:
            value = [sensor for sensor in value or [] if hass.states.get(sensor)]
        elif value and hass.states.get(value) is None:
            value = None
        marker = vol.Required if key == CONF_SOLAR else vol.Optional
        fields[marker(key, description={"suggested_value": value})] = field
    return vol.Schema(fields)


def validate_sensors(values: Mapping[str, Any]) -> dict[str, str]:
    """Errors for impossible combinations."""
    errors: dict[str, str] = {}
    if not values.get(CONF_SOLAR):
        errors[CONF_SOLAR] = "solar_required"
    if values.get(CONF_GRID_NET) and (values.get(CONF_GRID_IMPORT) or values.get(CONF_GRID_EXPORT)):
        errors[CONF_GRID_NET] = "grid_both"
    if values.get(CONF_BATTERY_NET) and (values.get(CONF_BATTERY_CHARGE) or values.get(CONF_BATTERY_DISCHARGE)):
        errors[CONF_BATTERY_NET] = "battery_both"
    return errors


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
            error.code if error.code in ("already_connected", "profile_required") else "cannot_connect"
        ) from error
    return session, status


class FlowError(Exception):
    """A form error key."""


class WattsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add Watts Occurrin’."""

    VERSION = 1

    def __init__(self) -> None:
        """Start empty."""
        self._data: dict[str, Any] = {}
        self._title = NAME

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
                return await self.async_step_sensors()
        return self.async_show_form(
            step_id="user",
            data_schema=self._code_schema(),
            errors=errors,
            description_placeholders={"app_url": APP_URL},
        )

    async def async_step_sensors(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the sensors to share, suggested from the Energy dashboard."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = validate_sensors(user_input)
            if not errors:
                return self.async_create_entry(title=self._title, data=self._data, options=clean(user_input))
            values = user_input
        else:
            values = await async_suggest(self.hass)
        return self.async_show_form(step_id="sensors", data_schema=sensor_schema(self.hass, values), errors=errors)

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


class WattsOptionsFlow(OptionsFlow):
    """Change which sensors are shared."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The same sensor form, filled in with the current choices."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = validate_sensors(user_input)
            if not errors:
                return self.async_create_entry(data=clean(user_input))
        values = user_input if user_input is not None else self.config_entry.options
        return self.async_show_form(step_id="init", data_schema=sensor_schema(self.hass, values), errors=errors)
