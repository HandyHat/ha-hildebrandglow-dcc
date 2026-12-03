"""Base entity for the Hildebrand Glow (DCC) integration."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .models import GlowMeter


class GlowMeterEntity[CoordinatorT: DataUpdateCoordinator[Any]](
    CoordinatorEntity[CoordinatorT]
):
    """An entity belonging to a meter's device."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: CoordinatorT, meter: GlowMeter, unique_id: str
    ) -> None:
        """Attach the entity to the meter's device."""
        super().__init__(coordinator)
        self.meter = meter
        self._attr_unique_id = unique_id
        self._attr_device_info = meter.device_info
