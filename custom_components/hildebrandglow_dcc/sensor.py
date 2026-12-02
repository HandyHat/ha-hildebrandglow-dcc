"""Sensor platform for the Hildebrand Glow (DCC) integration.

Unique IDs are unchanged from the versions before the switch to
coordinators, so existing entities and their history carry over. With the
MQTT feed switched on, the usage, tariff, power and meter register sensors
keep their unique IDs and take their values from the feed instead.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LIVE_STALE_AFTER, MANUFACTURER, MODEL
from .coordinator import (
    GlowAccountCoordinator,
    GlowMeterCoordinator,
    GlowPowerCoordinator,
    MeterData,
)
from .entity import GlowMeterEntity
from .glow_api import TariffHistoryEntry
from .helpers import POWER_UNITS, normalise_unit, reading_unit
from .models import GlowConfigEntry, GlowMeter, GlowMeterPoint

_LOGGER = logging.getLogger(__name__)

# Every entity is driven by a coordinator
PARALLEL_UPDATES = 0

CURRENCY = "GBP"


def _scaled(value: float | None, divisor: float, digits: int) -> float | None:
    """Return a value from the API scaled and rounded, or None."""
    if value is None:
        return None
    try:
        return round(float(value) / divisor, digits)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True, kw_only=True)
class GlowMeterSensorDescription(SensorEntityDescription):
    """Describes a sensor fed by a meter's polling coordinator."""

    value_fn: Callable[[MeterData], StateType]
    unique_id_fn: Callable[[GlowMeter], str]


USAGE = GlowMeterSensorDescription(
    key="usage",
    translation_key="usage",
    device_class=SensorDeviceClass.ENERGY,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    state_class=SensorStateClass.TOTAL_INCREASING,
    value_fn=lambda data: _scaled(data.usage, 1, 2),
    unique_id_fn=lambda meter: meter.resource.id,
)
# The cost resets to zero each day. The monetary device class only permits
# the total state class, so last_reset is published alongside it
COST = GlowMeterSensorDescription(
    key="cost",
    translation_key="cost",
    device_class=SensorDeviceClass.MONETARY,
    native_unit_of_measurement=CURRENCY,
    state_class=SensorStateClass.TOTAL,
    value_fn=lambda data: _scaled(data.cost, 100, 2),
    unique_id_fn=lambda meter: meter.cost_resource.id,
)
EXPORT = GlowMeterSensorDescription(
    key="export",
    translation_key="export",
    device_class=SensorDeviceClass.ENERGY,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    state_class=SensorStateClass.TOTAL_INCREASING,
    value_fn=lambda data: _scaled(data.export, 1, 2),
    unique_id_fn=lambda meter: meter.export_resource.id,
)
STANDING = GlowMeterSensorDescription(
    key="standing_charge",
    translation_key="standing_charge",
    device_class=SensorDeviceClass.MONETARY,
    native_unit_of_measurement=CURRENCY,
    suggested_display_precision=4,
    value_fn=lambda data: _scaled(
        data.rates.standing_charge if data.rates else None, 100, 4
    ),
    unique_id_fn=lambda meter: f"{meter.resource.id}-tariff",
)
# There is no device class for a price per unit of energy
RATE = GlowMeterSensorDescription(
    key="rate",
    translation_key="rate",
    native_unit_of_measurement=f"{CURRENCY}/{UnitOfEnergy.KILO_WATT_HOUR}",
    suggested_display_precision=4,
    value_fn=lambda data: _scaled(data.rates.rate if data.rates else None, 100, 4),
    unique_id_fn=lambda meter: f"{meter.resource.id}-rate",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GlowConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors for every meter on the account."""
    runtime = entry.runtime_data
    entities: list[SensorEntity] = []

    for meter in runtime.meters:
        coordinator = meter.coordinator
        mqtt = meter.mqtt_coordinator

        if mqtt is None:
            _remove_mqtt_only_entities(hass, meter)
            entities.append(GlowMeterSensor(coordinator, meter, USAGE))
            entities.append(GlowMeterSensor(coordinator, meter, STANDING))
            entities.append(GlowMeterSensor(coordinator, meter, RATE))
            if meter.power_coordinator is not None:
                entities.append(GlowApiPowerSensor(meter.power_coordinator, meter))
            if meter.meter_read is not None:
                entities.append(GlowApiMeterReadingSensor(coordinator, meter))
        else:
            # pylint: disable-next=import-outside-toplevel
            from .mqtt_sensor import mqtt_sensors

            entities.extend(mqtt_sensors(mqtt, meter, _is_energy_register(hass, meter)))

        if meter.cost_resource is not None:
            entities.append(GlowCostSensor(coordinator, meter, COST))
            entities.append(GlowTariffSensor(coordinator, meter))
        if meter.export_resource is not None:
            entities.append(GlowMeterSensor(coordinator, meter, EXPORT))
        entities.append(GlowLastReadingSensor(coordinator, meter))

    if runtime.account_coordinator is not None:
        entities.extend(
            GlowMeterPointSensor(runtime.account_coordinator, meter_point)
            for meter_point in runtime.meter_points
        )

    async_add_entities(entities)


def _remove_mqtt_only_entities(hass: HomeAssistant, meter: GlowMeter) -> None:
    """Remove the entities only the MQTT feed provides, once it is off.

    Otherwise they would sit unavailable for good. The entities the API
    mode also has keep their registry entries, for when it reports them.
    """
    registry = er.async_get(hass)
    if entity_id := registry.async_get_entity_id(
        "sensor", DOMAIN, f"{meter.resource.id}-export-meterread"
    ):
        registry.async_remove(entity_id)


def _is_energy_register(hass: HomeAssistant, meter: GlowMeter) -> bool:
    """Return whether the meter's reading entity already exists in energy units."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{meter.resource.id}-meterread"
    )
    entry = registry.async_get(entity_id) if entity_id else None
    return entry is not None and entry.original_device_class == SensorDeviceClass.ENERGY


class GlowMeterSensor(GlowMeterEntity[GlowMeterCoordinator], SensorEntity):
    """A sensor whose value comes straight from the meter's coordinator."""

    entity_description: GlowMeterSensorDescription

    def __init__(
        self,
        coordinator: GlowMeterCoordinator,
        meter: GlowMeter,
        description: GlowMeterSensorDescription,
    ) -> None:
        """Initialize the sensor from its description."""
        super().__init__(coordinator, meter, description.unique_id_fn(meter))
        self.entity_description = description
        if description.key == "usage" and meter.is_gas:
            # Same name, but with a gas icon in place of the energy one
            self._attr_translation_key = "gas_usage"

    @property
    def native_value(self) -> StateType:
        """Return the latest value."""
        return self.entity_description.value_fn(self.coordinator.data)


class GlowCostSensor(GlowMeterSensor):
    """Today's cost, which resets each day."""

    @property
    def last_reset(self) -> datetime | None:
        """Return the start of the day the cost covers."""
        return self.coordinator.data.cost_day_start


class GlowApiPowerSensor(GlowMeterEntity[GlowPowerCoordinator], SensorEntity):
    """The live power draw, polled from Glow hardware (CAD) via the API."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    # Hardware reporting in kW would otherwise be shown a thousand times low
    _attr_suggested_unit_of_measurement = UnitOfPower.WATT
    _attr_translation_key = "power"

    def __init__(self, coordinator: GlowPowerCoordinator, meter: GlowMeter) -> None:
        """Initialize the sensor with the unit reported at setup."""
        super().__init__(coordinator, meter, f"{meter.resource.id}-power")
        reported = normalise_unit(meter.current.units if meter.current else None)
        self._attr_native_unit_of_measurement = POWER_UNITS.get(
            reported, UnitOfPower.WATT
        )

    @property
    def available(self) -> bool:
        """Consider the sensor unavailable once the reading goes stale."""
        reading = self.coordinator.data
        return (
            super().available
            and reading is not None
            and dt_util.utcnow() - reading.timestamp < LIVE_STALE_AFTER
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the unit the API reported, which it sometimes omits."""
        reading = self.coordinator.data
        return {"reported_unit": reading.units if reading is not None else None}

    @property
    def native_value(self) -> float | None:
        """Return the latest power reading, in the unit registered at setup."""
        reading = self.coordinator.data
        if reading is None:
            return None
        reported = normalise_unit(reading.units)
        if (
            reported in POWER_UNITS
            and POWER_UNITS[reported] != self._attr_native_unit_of_measurement
        ):
            # Only a unit that is recognised and different is a reason to
            # withhold the value; an unreported unit is not
            _LOGGER.debug(
                "Ignoring a power reading for resource %s reported in %s, expected %s",
                self.meter.resource.id,
                reading.units,
                self._attr_native_unit_of_measurement,
            )
            return None
        return reading.value


class GlowApiMeterReadingSensor(GlowMeterEntity[GlowMeterCoordinator], SensorEntity):
    """The cumulative register reading of the meter itself.

    On a dual-rate meter, such as Economy 7, the API reports the combined
    total of the day and night registers, so the value will not match
    either of the figures the meter displays individually.
    """

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 3
    _attr_translation_key = "meter_reading"

    def __init__(self, coordinator: GlowMeterCoordinator, meter: GlowMeter) -> None:
        """Initialize the sensor from the reading probed during setup."""
        super().__init__(coordinator, meter, f"{meter.resource.id}-meterread")
        initial = meter.meter_read
        # Kept so that a later change of unit can be detected rather than
        # silently rescaling the register by a factor of a thousand
        self._units = initial.units
        self._warned_units: str | None = None

        device_class, unit = reading_unit(initial.units)
        if device_class is None:
            # The API does not always report a unit on this endpoint. Fall
            # back to the one from the resource definition rather than
            # dropping the sensor, which is the worse failure
            device_class, unit = reading_unit(meter.resource.base_unit)
            _LOGGER.warning(
                "The Glow API reported the meter register for the %s meter "
                "(id: %s) with an unrecognised unit (%r), so the unit from "
                "the resource definition (%r) is being used instead. If the "
                "reading looks wrong by a factor of a thousand, please open "
                "an issue quoting both units",
                meter.supply,
                meter.resource.id,
                initial.units,
                meter.resource.base_unit,
            )
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit
        if device_class == SensorDeviceClass.ENERGY:
            # Registers are reported in Wh by some meters and kWh by others,
            # so display them consistently whichever way they arrive
            self._attr_suggested_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_native_value = initial.value
        self._attr_extra_state_attributes = {
            "reported_unit": initial.units,
            "resource_base_unit": meter.resource.base_unit,
        }
        self._apply()

    def _apply(self) -> None:
        """Take the coordinator's reading if it is on the same scale."""
        reading = self.coordinator.data.meter_read
        if reading is None:
            return
        if normalise_unit(reading.units) != normalise_unit(self._units):
            # Storing a value on a different scale would corrupt the long
            # term statistics, so wait for the reload that recreates the
            # sensor against the new unit
            if self._warned_units != reading.units:
                self._warned_units = reading.units
                _LOGGER.warning(
                    "The Glow API changed the meter register unit for "
                    "resource %s from %s to %s. Ignoring the new reading; "
                    "reload the integration to rebuild the sensor with the "
                    "new unit",
                    self.meter.resource.id,
                    self._units,
                    reading.units,
                )
            return
        self._attr_native_value = reading.value

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._apply()
        super()._handle_coordinator_update()


class GlowTariffSensor(GlowMeterEntity[GlowMeterCoordinator], SensorEntity):
    """The tariff currently in effect.

    The state is the tariff's name and the full history, sorted oldest
    first, is exposed through the attributes with rates converted to GBP.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "tariff"

    def __init__(self, coordinator: GlowMeterCoordinator, meter: GlowMeter) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, meter, f"{meter.cost_resource.id}-tariff-history")

    def _current(self) -> TariffHistoryEntry | None:
        """Return the newest tariff that has taken effect."""
        history = self.coordinator.data.tariff_history
        if not history:
            return None
        now = dt_util.utcnow()
        current = None
        for entry in history:
            if entry.effective_from is None or entry.effective_from <= now:
                current = entry
        # If every effective date is in the future, fall back to the newest
        return current or history[-1]

    @property
    def native_value(self) -> str | None:
        """Return the name of the tariff in effect."""
        current = self._current()
        return current.name if current else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the tariff's rates and the full history."""
        current = self._current()
        if current is None:
            return {}
        return {
            "effective_from": current.effective_from,
            "rate": _scaled(current.rate, 100, 4),
            "standing_charge": _scaled(current.standing_charge, 100, 4),
            "history": [
                {
                    "name": entry.name,
                    "effective_from": entry.effective_from,
                    "rate": _scaled(entry.rate, 100, 4),
                    "standing_charge": _scaled(entry.standing_charge, 100, 4),
                }
                for entry in self.coordinator.data.tariff_history
            ],
        }


class GlowLastReadingSensor(GlowMeterEntity[GlowMeterCoordinator], SensorEntity):
    """The time of the newest reading the platform holds for the meter."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "last_reading"

    def __init__(self, coordinator: GlowMeterCoordinator, meter: GlowMeter) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, meter, f"{meter.resource.id}-last-time")
        self._attr_extra_state_attributes = {
            "data_available_from": meter.first_time,
            "resource_id": meter.resource.id,
            "classifier": meter.resource.classifier,
            "description": meter.resource.description,
        }

    @property
    def native_value(self) -> datetime | None:
        """Return the time of the newest reading."""
        return self.coordinator.data.last_time


class GlowMeterPointSensor(CoordinatorEntity[GlowAccountCoordinator], SensorEntity):
    """A meter point (MPAN/MPRN).

    The state is the meter point number. Verification status, consent
    expiry and the DCC inventory of the devices behind the meter point are
    exposed through the attributes.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True

    def __init__(
        self, coordinator: GlowAccountCoordinator, meter_point: GlowMeterPoint
    ) -> None:
        """Initialize the sensor from the data found during setup."""
        super().__init__(coordinator)
        point = meter_point.point
        self.meter_point = meter_point
        self._attr_unique_id = f"meterpoint-{point.mpxn}"
        # The type is missing on some accounts; name those generically
        self._attr_translation_key = (
            point.kind if point.kind in ("mpan", "mprn") else "meter_point"
        )
        self._attr_native_value = point.mpxn
        # Attach to the meter's device, or a device of its own when the API
        # can't say which meter the point belongs to
        if meter_point.meter is not None:
            self._attr_device_info = meter_point.meter.device_info
        else:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"meterpoint-{point.mpxn}")},
                manufacturer=MANUFACTURER,
                model=MODEL,
                name=f"Meter point {point.mpxn}",
            )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the consent state and the DCC inventory."""
        point = self.coordinator.data.meter_points.get(
            self.meter_point.point.mpxn, self.meter_point.point
        )
        return {
            "type": point.kind.upper(),
            "verified": point.is_verified,
            "consent_valid_until": point.valid_until,
            "inventory": [
                {
                    "device_type": entry.get("DeviceType"),
                    "manufacturer": entry.get("DeviceManufacturer"),
                    "model": entry.get("DeviceModel"),
                    "firmware_version": entry.get("DeviceFirmwareVersion"),
                    "status": entry.get("DeviceStatus"),
                    "eui": entry.get("EUI"),
                    "smets_version": entry.get("SmetsVersion"),
                    "date_commissioned": entry.get("DateCommissioned"),
                }
                for entry in self.meter_point.inventory
            ],
        }
