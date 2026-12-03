"""Binary sensor platform for the Hildebrand Glow (DCC) integration.

Provides a connectivity sensor for Glow gateway hardware (IHD/CAD). Devices
that never report packet timestamps, such as the meters themselves on
DCC-only accounts, are skipped, so accounts without hardware simply get no
binary sensors.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, GATEWAY_OFFLINE_AFTER, MANUFACTURER
from .coordinator import GlowAccountCoordinator
from .models import GlowConfigEntry, GlowGateway

# Every entity is driven by a coordinator
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GlowConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a connectivity sensor for each gateway."""
    runtime = entry.runtime_data
    if runtime.account_coordinator is None:
        return
    async_add_entities(
        GatewayConnectivity(runtime.account_coordinator, gateway)
        for gateway in runtime.gateways
    )


class GatewayConnectivity(
    CoordinatorEntity[GlowAccountCoordinator], BinarySensorEntity
):
    """Whether a Glow gateway (IHD/CAD) is sending data to the platform."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # No name or translation key: the entity takes its device class's name,
    # "Connectivity"
    _attr_has_entity_name = True

    def __init__(
        self, coordinator: GlowAccountCoordinator, gateway: GlowGateway
    ) -> None:
        """Initialize the sensor for one gateway."""
        super().__init__(coordinator)
        device = gateway.device
        self.device = device
        self._attr_unique_id = f"{device.id}-connectivity"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.id)},
            manufacturer=MANUFACTURER,
            model=device.description or "Glow gateway",
            name=device.description or "Glow gateway",
        )

    @property
    def _last_seen(self) -> datetime | None:
        """Return when the gateway last reported."""
        return self.coordinator.data.last_seen.get(self.device.id)

    @property
    def is_on(self) -> bool | None:
        """Derive connectivity from the age of the last reported packet."""
        last_seen = self._last_seen
        if last_seen is None:
            return None
        return dt_util.utcnow() - last_seen < GATEWAY_OFFLINE_AFTER

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose when the gateway last reported and its hardware IDs."""
        attrs: dict[str, Any] = {"last_seen": self._last_seen}
        if self.device.hardware_id:
            attrs["hardware_id"] = self.device.hardware_id
        if self.device.hardware_ids:
            attrs.update(
                {
                    f"hardware_id_{key}": value
                    for key, value in self.device.hardware_ids.items()
                }
            )
        return attrs
