"""Data model shared by the Hildebrand Glow (DCC) platforms."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN, ELECTRICITY_USAGE, GAS_USAGE, MANUFACTURER, MODEL
from .glow_api import (
    CurrentReading,
    GlowApiClient,
    GlowDevice,
    MeterPoint,
    Resource,
    VirtualEntity,
)

if TYPE_CHECKING:
    from .coordinator import (
        GlowAccountCoordinator,
        GlowMeterCoordinator,
        GlowPowerCoordinator,
    )
    from .mqtt import GlowMqttCoordinator, GlowMqttFeed

type GlowConfigEntry = ConfigEntry[GlowRuntimeData]


def supply_type(classifier: str) -> str:
    """Return the supply a usage classifier belongs to."""
    if classifier.startswith("electricity."):
        return "electricity"
    if classifier.startswith("gas."):
        return "gas"
    return "unknown"


@dataclass
class GlowMeter:
    """A smart meter: its usage resource and everything attached to it."""

    resource: Resource
    virtual_entity: VirtualEntity
    cost_resource: Resource | None = None
    export_resource: Resource | None = None
    # The meter's own identifying number, when the API can report it
    serial_number: str | None = None
    # The meter point (MPAN/MPRN) the meter sits behind, used to route MQTT
    # messages to the right meter on accounts with more than one
    mpxn: str | None = None
    # Results of the startup probes of the hardware-only endpoints
    current: CurrentReading | None = None
    meter_read: CurrentReading | None = None
    first_time: datetime | None = None
    coordinator: GlowMeterCoordinator = field(init=False, repr=False)
    power_coordinator: GlowPowerCoordinator | None = field(default=None, repr=False)
    mqtt_coordinator: GlowMqttCoordinator | None = field(default=None, repr=False)

    @property
    def supply(self) -> str:
        """Return the supply type of the meter: electricity or gas."""
        return supply_type(self.resource.classifier)

    @property
    def is_electricity(self) -> bool:
        """Return whether this is an electricity meter."""
        return self.resource.classifier == ELECTRICITY_USAGE

    @property
    def is_gas(self) -> bool:
        """Return whether this is a gas meter."""
        return self.resource.classifier == GAS_USAGE

    @property
    def name(self) -> str:
        """Return the device name, including the virtual entity's if it has one."""
        if self.virtual_entity.name:
            return f"{self.virtual_entity.name} smart {self.supply} meter"
        return f"Smart {self.supply} meter"

    @property
    def device_info(self) -> DeviceInfo:
        """Return the device all of this meter's entities belong to."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.resource.id)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=self.name,
            serial_number=self.serial_number,
        )


@dataclass
class GlowMeterPoint:
    """A meter point (MPAN/MPRN) with the DCC inventory behind it."""

    point: MeterPoint
    inventory: list[dict]
    meter: GlowMeter | None


@dataclass
class GlowGateway:
    """A Glow IHD/CAD that reports packet timestamps to the platform."""

    device: GlowDevice


@dataclass
class GlowRuntimeData:
    """Everything a loaded config entry holds."""

    client: GlowApiClient
    meters: list[GlowMeter]
    meter_points: list[GlowMeterPoint]
    gateways: list[GlowGateway]
    account_coordinator: GlowAccountCoordinator | None = None
    mqtt_feed: GlowMqttFeed | None = None
