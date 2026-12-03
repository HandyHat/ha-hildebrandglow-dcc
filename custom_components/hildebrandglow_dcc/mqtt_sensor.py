"""Sensors fed by the MQTT feed from Glow hardware.

They reuse the unique IDs of the sensors they replace, so switching the
feed on or off keeps the entities and their history.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy, UnitOfPower, UnitOfVolume
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .const import LIVE_STALE_AFTER
from .entity import GlowMeterEntity
from .models import GlowMeter
from .mqtt import GlowMqttCoordinator, MqttMeterData

CURRENCY = "GBP"


def _rounded(value: float | None, digits: int) -> float | None:
    """Round a value from the feed, passing None through."""
    return None if value is None else round(value, digits)


@dataclass(frozen=True, kw_only=True)
class GlowMqttSensorDescription(SensorEntityDescription):
    """Describes a sensor fed by the MQTT feed."""

    value_fn: Callable[[MqttMeterData], StateType]
    unique_suffix: str = ""


USAGE = GlowMqttSensorDescription(
    key="usage",
    translation_key="usage",
    device_class=SensorDeviceClass.ENERGY,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    state_class=SensorStateClass.TOTAL_INCREASING,
    suggested_display_precision=3,
    value_fn=lambda data: _rounded(data.import_day, 3),
)
STANDING = GlowMqttSensorDescription(
    key="standing_charge",
    translation_key="standing_charge",
    device_class=SensorDeviceClass.MONETARY,
    native_unit_of_measurement=CURRENCY,
    suggested_display_precision=4,
    value_fn=lambda data: _rounded(data.standing_charge, 4),
    unique_suffix="-tariff",
)
RATE = GlowMqttSensorDescription(
    key="rate",
    translation_key="rate",
    native_unit_of_measurement=f"{CURRENCY}/{UnitOfEnergy.KILO_WATT_HOUR}",
    suggested_display_precision=4,
    value_fn=lambda data: _rounded(data.unit_rate, 4),
    unique_suffix="-rate",
)
ELECTRICITY_REGISTER = GlowMqttSensorDescription(
    key="meter_reading",
    translation_key="meter_reading",
    device_class=SensorDeviceClass.ENERGY,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    state_class=SensorStateClass.TOTAL_INCREASING,
    suggested_display_precision=3,
    value_fn=lambda data: data.import_cumulative,
    unique_suffix="-meterread",
)
# Gas meters register volume. The feed reports it in m³, and any other
# volume unit is converted to that
GAS_REGISTER = GlowMqttSensorDescription(
    key="meter_reading",
    translation_key="meter_reading",
    device_class=SensorDeviceClass.GAS,
    native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
    state_class=SensorStateClass.TOTAL_INCREASING,
    suggested_display_precision=3,
    value_fn=lambda data: data.volume_cumulative,
    unique_suffix="-meterread",
)
# Where the meter reading sensor already exists as an energy register (from
# the API, which reports some gas registers in kWh), it stays one, so that
# switching to the feed doesn't change its unit and break its statistics
GAS_ENERGY_REGISTER = GlowMqttSensorDescription(
    key="meter_reading",
    translation_key="meter_reading",
    device_class=SensorDeviceClass.ENERGY,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    state_class=SensorStateClass.TOTAL_INCREASING,
    suggested_display_precision=3,
    value_fn=lambda data: data.import_cumulative,
    unique_suffix="-meterread",
)
# Most homes don't export, so this is opt-in
EXPORT_REGISTER = GlowMqttSensorDescription(
    key="export_meter_reading",
    translation_key="export_meter_reading",
    device_class=SensorDeviceClass.ENERGY,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    state_class=SensorStateClass.TOTAL_INCREASING,
    suggested_display_precision=3,
    entity_registry_enabled_default=False,
    value_fn=lambda data: data.export_cumulative,
    unique_suffix="-export-meterread",
)


def mqtt_sensors(
    coordinator: GlowMqttCoordinator, meter: GlowMeter, gas_register_is_energy: bool
) -> list[SensorEntity]:
    """Return the MQTT-fed sensors for a meter.

    gas_register_is_energy says whether the gas meter's existing meter
    reading entity is an energy register rather than a volume one.
    """
    sensors: list[SensorEntity] = [
        GlowMqttSensor(coordinator, meter, USAGE),
        GlowMqttSensor(coordinator, meter, STANDING),
        GlowMqttSensor(coordinator, meter, RATE),
    ]
    if meter.is_electricity:
        sensors.append(GlowMqttSensor(coordinator, meter, ELECTRICITY_REGISTER))
        sensors.append(GlowMqttSensor(coordinator, meter, EXPORT_REGISTER))
        sensors.append(GlowMqttPowerSensor(coordinator, meter))
    elif gas_register_is_energy:
        sensors.append(GlowMqttSensor(coordinator, meter, GAS_ENERGY_REGISTER))
    else:
        sensors.append(GlowMqttSensor(coordinator, meter, GAS_REGISTER))
    return sensors


class GlowMqttSensor(GlowMeterEntity[GlowMqttCoordinator], SensorEntity):
    """A sensor whose value comes from the MQTT feed."""

    entity_description: GlowMqttSensorDescription

    def __init__(
        self,
        coordinator: GlowMqttCoordinator,
        meter: GlowMeter,
        description: GlowMqttSensorDescription,
    ) -> None:
        """Initialize the sensor from its description."""
        super().__init__(
            coordinator, meter, meter.resource.id + description.unique_suffix
        )
        self.entity_description = description
        if description.key == "usage" and meter.is_gas:
            self._attr_translation_key = "gas_usage"

    @property
    def native_value(self) -> StateType:
        """Return the latest value published for the meter."""
        data = self.coordinator.data
        return None if data is None else self.entity_description.value_fn(data)


class GlowMqttPowerSensor(GlowMeterEntity[GlowMqttCoordinator], SensorEntity):
    """The live power draw published by the hardware."""

    _attr_device_class = SensorDeviceClass.POWER
    # The feed's power is converted to kW whatever unit it arrives in
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_unit_of_measurement = UnitOfPower.WATT
    _attr_translation_key = "power"

    def __init__(self, coordinator: GlowMqttCoordinator, meter: GlowMeter) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, meter, f"{meter.resource.id}-power")

    @property
    def available(self) -> bool:
        """Consider the sensor unavailable once the feed goes quiet."""
        data = self.coordinator.data
        return (
            super().available
            and data is not None
            and dt_util.utcnow() - data.received < LIVE_STALE_AFTER
        )

    @property
    def native_value(self) -> float | None:
        """Return the latest power reading."""
        data = self.coordinator.data
        return None if data is None else data.power
