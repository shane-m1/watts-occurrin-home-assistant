"""Diagnostic sensors: how the uploads are going."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WattsConfigEntry
from .const import APP_URL, DOMAIN, NAME
from .uploader import Uploader


@dataclass(frozen=True, kw_only=True)
class WattsSensorDescription(SensorEntityDescription):
    """How to read one value off the uploader."""

    value: Callable[[Uploader], int | str | datetime | None]


SENSORS = (
    WattsSensorDescription(
        key="queued_minutes",
        translation_key="queued_minutes",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="min",
        value=lambda u: len(u.queue),
    ),
    WattsSensorDescription(
        key="last_upload",
        translation_key="last_upload",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda u: u.last_success_at,
    ),
    WattsSensorDescription(
        key="next_upload",
        translation_key="next_upload",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda u: u.next_push_at,
    ),
    WattsSensorDescription(
        key="upload_status",
        translation_key="upload_status",
        device_class=SensorDeviceClass.ENUM,
        options=["ok", "waiting", "offline", "signed_out", "error"],
        value=lambda u: upload_status(u),
    ),
)


def upload_status(uploader: Uploader) -> str:
    """One word for how uploads are going."""
    if uploader.auth_failed:
        return "signed_out"
    error = uploader.last_error
    if error is None:
        return "ok" if uploader.last_success_at else "waiting"
    if error == "rate_limited":
        return "waiting"
    if error == "offline":
        return "offline"
    return "error"


async def async_setup_entry(
    hass: HomeAssistant, entry: WattsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the diagnostic sensors."""
    async_add_entities(WattsSensor(entry, description) for description in SENSORS)


class WattsSensor(SensorEntity):
    """One diagnostic value."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False
    entity_description: WattsSensorDescription

    def __init__(self, entry: WattsConfigEntry, description: WattsSensorDescription) -> None:
        """Attach to the entry's uploader."""
        self.entity_description = description
        self._uploader = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=NAME,
            manufacturer=NAME,
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=APP_URL,
        )

    @property
    def native_value(self) -> int | str | datetime | None:
        """Read the value now."""
        return self.entity_description.value(self._uploader)

    async def async_added_to_hass(self) -> None:
        """Update when the uploader changes."""
        self.async_on_remove(self._uploader.async_add_listener(self.async_write_ha_state))
