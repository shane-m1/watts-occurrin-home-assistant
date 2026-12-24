"""Watts Occurrin’: share your solar from Home Assistant."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .api import WattsAuthError, WattsClient, WattsConnectionError, WattsError
from .const import CONF_API_URL, CONF_SESSION_TOKEN, DEFAULT_API_URL, DOMAIN
from .meter import Meter
from .samples import Reader
from .uploader import STORAGE_VERSION, Uploader

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

type WattsConfigEntry = ConfigEntry[Uploader]


def client_for(hass: HomeAssistant, entry: ConfigEntry) -> WattsClient:
    """An API client with the entry's session."""
    return WattsClient(
        async_get_clientsession(hass), entry.data.get(CONF_API_URL, DEFAULT_API_URL), entry.data[CONF_SESSION_TOKEN]
    )


async def async_setup_entry(hass: HomeAssistant, entry: WattsConfigEntry) -> bool:
    """Link Home Assistant to the account, then start reading and pushing."""
    client = client_for(hass, entry)
    try:
        await client.link()
    except WattsAuthError as error:
        raise ConfigEntryAuthFailed("Enter a new connection code from Watts Occurrin’") from error
    except WattsConnectionError as error:
        raise ConfigEntryNotReady(f"Can't reach Watts Occurrin’: {error}") from error
    except WattsError as error:
        if error.code in ("already_connected", "hub_exclusive"):
            raise ConfigEntryError(
                "Your Watts Occurrin’ account is connected to another inverter. "
                "Disconnect it under My system in the app first."
            ) from error
        if error.code == "profile_required":
            raise ConfigEntryError("Save your system under My system in the Watts Occurrin’ app first.") from error
        raise ConfigEntryNotReady(str(error)) from error

    uploader = Uploader(hass, entry, client, Reader(entry.options), Meter(hass, entry.options))
    await uploader.async_start()
    entry.runtime_data = uploader
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # In the background: adding up the past 30 days' energy shouldn't hold up set-up.
    entry.async_create_background_task(hass, uploader.async_send_first(), f"{DOMAIN} first push")
    return True


async def _async_options_updated(hass: HomeAssistant, entry: WattsConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: WattsConfigEntry) -> bool:
    """Stop pushing; queued readings are saved and sent after the next start."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Sign the connection out when the integration is deleted."""
    try:
        await client_for(hass, entry).sign_out()
    except WattsError as error:
        _LOGGER.info("Couldn't sign out of Watts Occurrin’: %s", error)
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
