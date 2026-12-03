"""MQTT feed from Glow hardware (IHD or Glow Stick).

The hardware publishes JSON to {prefix}/{device id}/SENSOR/electricitymeter
and {prefix}/{device id}/SENSOR/gasmeter every few seconds, e.g.

    {"electricitymeter": {"timestamp": "2022-06-11T20:38:00Z",
      "energy": {"export": {"cumulative": 0.000, "units": "kWh"},
                 "import": {"cumulative": 6613.405, "day": 13.252,
                            "week": 141.710, "month": 293.598,
                            "units": "kWh", "mpan": "1234",
                            "supplier": "ABC ENERGY",
                            "price": {"unitrate": 0.04998,
                                      "standingcharge": 0.24030}}},
      "power": {"value": 0.951, "units": "kW"}}}

The gas payload has the same shape under "gasmeter", with "mprn" in place
of "mpan" and the volume register in "cumulativevol"/"cumulativevolunits".
Prices are in GBP. The subscription goes through Home Assistant's own MQTT
integration, so it works with the hardware publishing either straight to
the Home Assistant broker or to a broker bridged to it.

This module imports the MQTT integration, so it is only imported once the
feed has been switched on.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time
import json
import logging
from typing import Any

from homeassistant.components import mqtt
from homeassistant.const import UnitOfEnergy, UnitOfPower, UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import (
    BaseUnitConverter,
    EnergyConverter,
    PowerConverter,
    VolumeConverter,
)

from .const import ACCOUNT_SCAN_INTERVAL
from .helpers import ENERGY_UNITS, POWER_UNITS, VOLUME_UNITS, normalise_unit
from .models import GlowConfigEntry, GlowMeter

_LOGGER = logging.getLogger(__name__)

ELECTRICITY_TOPIC = "electricitymeter"
GAS_TOPIC = "gasmeter"
# The hardware reports this power value when it has no valid reading
INVALID_POWER = -8388.608
# The hardware's clock and Home Assistant's never agree exactly, so the day
# total is allowed to reset any time up to this long after local midnight
DAY_RESET_GRACE = time(2, 0)


def _number(value: Any) -> float | None:
    """Return a payload value as a float, or None if it isn't a number."""
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _in_unit(
    value: float | None,
    units: Any,
    table: dict[str, str],
    converter: type[BaseUnitConverter],
    target: str,
) -> float | None:
    """Convert a payload value to the unit its sensor is registered in.

    Every message is brought to one unit here, so that a sensor's unit never
    changes between messages and a register reported in Wh isn't taken as
    kWh. A missing or unrecognised unit is taken to already be the usual
    one, which is what the hardware sends.
    """
    if value is None:
        return None
    unit = table.get(normalise_unit(units if isinstance(units, str) else None))
    if unit is None or unit == target:
        return value
    return converter.convert(value, unit, target)


def _energy(value: float | None, units: Any) -> float | None:
    """Return an energy value from the payload in kWh."""
    return _in_unit(
        value, units, ENERGY_UNITS, EnergyConverter, UnitOfEnergy.KILO_WATT_HOUR
    )


def _dict(value: Any) -> dict:
    """Return a payload value if it is an object, else an empty one."""
    return value if isinstance(value, dict) else {}


@dataclass
class MqttMeterData:
    """The latest values the hardware published for one meter."""

    # When the message arrived, used to spot a feed that has gone quiet
    received: datetime
    # When the hardware says the meter reported the values
    timestamp: datetime | None = None
    power: float | None = None
    power_units: str | None = None
    import_cumulative: float | None = None
    import_day: float | None = None
    import_units: str | None = None
    export_cumulative: float | None = None
    volume_cumulative: float | None = None
    volume_units: str | None = None
    # GBP per kWh and GBP per day
    unit_rate: float | None = None
    standing_charge: float | None = None
    supplier: str | None = None
    # The local date on which the day total was last allowed to fall, so
    # that it resets at most once a day, and the total it fell from
    day_reset_on: date | None = None
    day_before_reset: float | None = None


def parse_meter_payload(body: dict, received: datetime) -> MqttMeterData:
    """Build the data for one meter from the body of an MQTT message."""
    energy = _dict(body.get("energy"))
    imported = _dict(energy.get("import"))
    exported = _dict(energy.get("export"))
    price = _dict(imported.get("price"))
    power = _dict(body.get("power"))

    power_value = _number(power.get("value"))
    if power_value is not None and round(power_value, 3) == INVALID_POWER:
        power_value = None

    timestamp = None
    if isinstance(body.get("timestamp"), str):
        timestamp = dt_util.parse_datetime(body["timestamp"])

    import_units = imported.get("units")
    return MqttMeterData(
        received=received,
        timestamp=timestamp,
        power=_in_unit(
            power_value,
            power.get("units"),
            POWER_UNITS,
            PowerConverter,
            UnitOfPower.KILO_WATT,
        ),
        power_units=power.get("units"),
        import_cumulative=_energy(_number(imported.get("cumulative")), import_units),
        import_day=_energy(_number(imported.get("day")), import_units),
        import_units=import_units,
        export_cumulative=_energy(
            _number(exported.get("cumulative")), exported.get("units")
        ),
        volume_cumulative=_in_unit(
            _number(imported.get("cumulativevol")),
            imported.get("cumulativevolunits"),
            VOLUME_UNITS,
            VolumeConverter,
            UnitOfVolume.CUBIC_METERS,
        ),
        volume_units=imported.get("cumulativevolunits"),
        unit_rate=_number(price.get("unitrate")),
        standing_charge=_number(price.get("standingcharge")),
        supplier=imported.get("supplier"),
    )


def merge_meter_data(
    previous: MqttMeterData | None, new: MqttMeterData
) -> MqttMeterData:
    """Merge a new message into the previous values for the meter.

    The hardware occasionally publishes zeros or dips in the registers.
    Passing those through would make Home Assistant's long term statistics
    count the whole register again when it recovers, so:

    - a missing value keeps the previous one;
    - a register (cumulative) that is zero or lower than before is ignored;
    - the day total may only fall once a day, as it resets around local
      midnight (see _day_total);
    - a zero price is ignored, as the hardware sends it before it knows
      the tariff.
    """
    if previous is None:
        merged = replace(new)
        for attr in ("import_cumulative", "export_cumulative", "volume_cumulative"):
            if not getattr(merged, attr):
                setattr(merged, attr, None)
        for attr in ("unit_rate", "standing_charge"):
            if not getattr(merged, attr):
                setattr(merged, attr, None)
        return merged

    merged = replace(previous, received=new.received)
    for attr in (
        "timestamp",
        "power",
        "power_units",
        "import_units",
        "volume_units",
        "supplier",
    ):
        if getattr(new, attr) is not None:
            setattr(merged, attr, getattr(new, attr))
    # Power is the one value that is better unknown than stale
    if new.power is None:
        merged.power = None

    for attr in ("import_cumulative", "export_cumulative", "volume_cumulative"):
        value = getattr(new, attr)
        old = getattr(previous, attr)
        if not value:
            continue
        if old is not None and value < old:
            _LOGGER.debug("Ignoring %s falling from %s to %s", attr, old, value)
            continue
        setattr(merged, attr, value)

    if new.import_day is not None:
        _day_total(previous, new, merged)

    for attr in ("unit_rate", "standing_charge"):
        if getattr(new, attr):
            setattr(merged, attr, getattr(new, attr))
    return merged


def _day_total(
    previous: MqttMeterData, new: MqttMeterData, merged: MqttMeterData
) -> None:
    """Take the day total from a new message if it is believable.

    A rise is always taken. A fall is the daily reset only if the total
    hasn't reset yet today and either it is shortly after local midnight
    or the feed was quiet over midnight. Anything else is a glitch. Going by
    the time of day rather than by the date of the previous message matters
    because the hardware's clock and Home Assistant's differ: the first
    messages after midnight can still carry yesterday's total.
    """
    now = dt_util.as_local(new.received)
    if previous.import_day is None or new.import_day >= previous.import_day:
        if (
            previous.day_reset_on == now.date()
            and previous.day_before_reset is not None
            and now.time() < DAY_RESET_GRACE
            and new.import_day >= previous.day_before_reset
        ):
            # Yesterday's total again, just after a fall: the fall was a
            # glitch, or the hardware hasn't reset yet. Hold the low value
            # rather than count yesterday twice; the real reset then
            # arrives as a rise from it
            _LOGGER.debug(
                "Ignoring the day total returning to %s after the reset",
                new.import_day,
            )
            return
        merged.import_day = new.import_day
        return

    quiet_over_midnight = dt_util.as_local(previous.received).date() != now.date()
    if previous.day_reset_on != now.date() and (
        now.time() < DAY_RESET_GRACE or quiet_over_midnight
    ):
        merged.import_day = new.import_day
        merged.day_reset_on = now.date()
        merged.day_before_reset = previous.import_day
        return

    _LOGGER.debug(
        "Ignoring the day total falling from %s to %s",
        previous.import_day,
        new.import_day,
    )


class GlowMqttCoordinator(DataUpdateCoordinator[MqttMeterData | None]):
    """Hold the values pushed over MQTT for one meter.

    Nothing is polled: the update interval only makes the entities
    re-check whether the feed has gone quiet when no messages arrive.
    """

    config_entry: GlowConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: GlowConfigEntry, meter: GlowMeter
    ) -> None:
        """Initialize the coordinator with no data yet."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{meter.name} MQTT ({meter.resource.id})",
            update_interval=ACCOUNT_SCAN_INTERVAL,
        )
        self.meter = meter
        self.data = None

    async def _async_update_data(self) -> MqttMeterData | None:
        """Keep the pushed data; the listeners re-check its age."""
        return self.data

    @callback
    def async_handle(self, new: MqttMeterData) -> None:
        """Take in a newly published message for this meter."""
        self.async_set_updated_data(merge_meter_data(self.data, new))


class GlowMqttFeed:
    """Subscribe to the hardware's topics and route messages to meters."""

    def __init__(
        self, hass: HomeAssistant, prefix: str, meters: list[GlowMeter]
    ) -> None:
        """Initialize the feed for the meters that have an MQTT coordinator."""
        self.hass = hass
        self.prefix = prefix.rstrip("/")
        self.meters = [m for m in meters if m.mqtt_coordinator is not None]
        # The most recent payload per topic, for diagnostics
        self.last_payloads: dict[str, Any] = {}
        self._unroutable: set[str] = set()

    @property
    def topic(self) -> str:
        """Return the topic filter covering both meters of every device."""
        return f"{self.prefix}/+/SENSOR/+"

    async def async_subscribe(self) -> Any:
        """Subscribe to the feed, returning the unsubscribe callback."""
        return await mqtt.async_subscribe(
            self.hass, self.topic, self._async_message_received, qos=1
        )

    def _route(self, kind: str, mpxn: str | None) -> GlowMeter | None:
        """Pick the meter a message belongs to.

        The meter point number in the message is matched against the one
        found for each meter at setup. When it can't be matched, an account
        with a single meter of that supply still gets its data.
        """
        supply = "electricity" if kind == ELECTRICITY_TOPIC else "gas"
        candidates = [m for m in self.meters if m.supply == supply]
        if mpxn:
            for meter in candidates:
                if meter.mpxn == mpxn:
                    return meter
        if len(candidates) == 1:
            return candidates[0]
        return None

    @callback
    def _async_message_received(self, msg: mqtt.ReceiveMessage) -> None:
        """Handle a message published by the hardware."""
        kind = msg.topic.rsplit("/", 1)[-1]
        if kind not in (ELECTRICITY_TOPIC, GAS_TOPIC):
            return
        try:
            payload = json.loads(msg.payload)
        except ValueError:
            _LOGGER.debug("Ignoring a message on %s that is not JSON", msg.topic)
            return
        body = _dict(payload).get(kind)
        if not isinstance(body, dict):
            _LOGGER.debug("Ignoring a message on %s without %s data", msg.topic, kind)
            return
        self.last_payloads[msg.topic] = payload

        imported = _dict(_dict(body.get("energy")).get("import"))
        mpxn = (
            imported.get("mpan") if kind == ELECTRICITY_TOPIC else imported.get("mprn")
        )
        mpxn = str(mpxn) if mpxn not in (None, "") else None
        meter = self._route(kind, mpxn)
        if meter is None or meter.mqtt_coordinator is None:
            if msg.topic not in self._unroutable:
                self._unroutable.add(msg.topic)
                _LOGGER.warning(
                    "Could not match the MQTT messages on %s to a meter on "
                    "the Glow account; they will be ignored",
                    msg.topic,
                )
            return
        meter.mqtt_coordinator.async_handle(parse_meter_payload(body, dt_util.utcnow()))
