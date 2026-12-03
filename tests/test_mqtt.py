"""Tests for the MQTT feed."""

from __future__ import annotations

from datetime import timedelta
import json

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
)

from custom_components.hildebrandglow_dcc.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import ELEC, ELEC_COST, GAS, MPAN, MPRN
from .test_sensor import state_of


def electricity(mpan=MPAN, cumulative=6613.405, day=13.252, power=0.951):
    return json.dumps(
        {
            "electricitymeter": {
                "timestamp": "2022-06-11T20:38:00Z",
                "energy": {
                    "export": {"cumulative": 2.5, "units": "kWh"},
                    "import": {
                        "cumulative": cumulative,
                        "day": day,
                        "week": 141.710,
                        "month": 293.598,
                        "units": "kWh",
                        "mpan": mpan,
                        "supplier": "ABC ENERGY",
                        "price": {"unitrate": 0.24998, "standingcharge": 0.5403},
                    },
                },
                "power": {"value": power, "units": "kW"},
            }
        }
    )


def gas(mprn=MPRN):
    return json.dumps(
        {
            "gasmeter": {
                "timestamp": "2022-06-11T20:53:52Z",
                "energy": {
                    "export": {"cumulative": 0.0, "units": "kWh"},
                    "import": {
                        "cumulative": 17940.852,
                        "day": 11.128,
                        "units": "kWh",
                        "cumulativevol": 1592.101,
                        "cumulativevolunits": "m3",
                        "mprn": mprn,
                        "supplier": "---",
                        "price": {"unitrate": 0.0732, "standingcharge": 0.1785},
                    },
                },
                "power": {"value": 0.0, "units": "kW"},
            }
        }
    )


@pytest.fixture
async def mqtt_entry(hass: HomeAssistant, mqtt_mock, mock_client) -> MockConfigEntry:
    """Set up an entry with the MQTT feed switched on."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user@example.com",
        data={"username": "user@example.com", "password": "secret"},
        options={"mqtt_enabled": True, "mqtt_topic_prefix": "glow"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_mqtt_feed(hass: HomeAssistant, mqtt_entry, mock_client) -> None:
    """Messages are routed by meter point and replace the polled values."""
    # The hardware-only endpoints aren't polled when the feed is on
    mock_client.get_current.assert_not_called()
    mock_client.get_meter_read.assert_not_called()
    assert state_of(hass, ELEC).state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "glow/AABBCC/SENSOR/electricitymeter", electricity())
    async_fire_mqtt_message(hass, "glow/AABBCC/SENSOR/gasmeter", gas())
    await hass.async_block_till_done()

    assert state_of(hass, ELEC).state == "13.252"
    assert state_of(hass, f"{ELEC}-power").state == "951.0"
    assert state_of(hass, f"{ELEC}-power").attributes["unit_of_measurement"] == "W"
    assert state_of(hass, f"{ELEC}-meterread").state == "6613.405"
    assert state_of(hass, f"{ELEC}-rate").state == "0.25"
    assert state_of(hass, f"{ELEC}-tariff").state == "0.5403"
    assert state_of(hass, GAS).state == "11.128"
    assert state_of(hass, f"{GAS}-meterread").state == "1592.101"
    # Cost still comes from the API
    assert state_of(hass, ELEC_COST).state == "3.46"
    # The export register is opt-in
    entry = er.async_get(hass).async_get(
        er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"{ELEC}-export-meterread"
        )
    )
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_mqtt_glitches_ignored(hass: HomeAssistant, mqtt_entry) -> None:
    """Zero registers, dips and the invalid power marker are filtered out."""
    topic = "glow/AABBCC/SENSOR/electricitymeter"
    async_fire_mqtt_message(hass, topic, electricity())
    await hass.async_block_till_done()

    async_fire_mqtt_message(
        hass, topic, electricity(cumulative=0, day=0.5, power=-8388.608)
    )
    await hass.async_block_till_done()
    assert state_of(hass, f"{ELEC}-meterread").state == "6613.405"
    assert state_of(hass, ELEC).state == "13.252"
    assert state_of(hass, f"{ELEC}-power").state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, topic, "not json")
    await hass.async_block_till_done()
    assert state_of(hass, f"{ELEC}-meterread").state == "6613.405"


async def test_mqtt_power_goes_stale(hass: HomeAssistant, mqtt_entry, freezer) -> None:
    """The power sensor turns unavailable when the feed goes quiet."""
    async_fire_mqtt_message(hass, "glow/AABBCC/SENSOR/electricitymeter", electricity())
    await hass.async_block_till_done()
    assert state_of(hass, f"{ELEC}-power").state == "951.0"

    freezer.tick(timedelta(minutes=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert state_of(hass, f"{ELEC}-power").state == STATE_UNAVAILABLE

    # The next message brings it back
    async_fire_mqtt_message(hass, "glow/AABBCC/SENSOR/electricitymeter", electricity())
    await hass.async_block_till_done()
    assert state_of(hass, f"{ELEC}-power").state == "951.0"


async def test_mqtt_unknown_meter_point_single_meter(
    hass: HomeAssistant, mqtt_entry
) -> None:
    """With one meter per supply an unmatched meter point still routes."""
    async_fire_mqtt_message(
        hass, "glow/AABBCC/SENSOR/electricitymeter", electricity(mpan="other")
    )
    await hass.async_block_till_done()
    assert state_of(hass, ELEC).state == "13.252"


def _at(hour: int, minute: int, day: int = 2):
    """Return a UTC receive time for a local wall-clock time."""
    from datetime import datetime

    local = datetime(2026, 1, day, hour, minute, tzinfo=dt_util.get_default_time_zone())
    return dt_util.as_utc(local)


def _day(received, value):
    from custom_components.hildebrandglow_dcc.mqtt import MqttMeterData

    return MqttMeterData(received=received, import_day=value)


async def test_day_total_resets_after_late_midnight(hass: HomeAssistant) -> None:
    """A reset a little after midnight is taken even if yesterday's total arrived first."""
    from custom_components.hildebrandglow_dcc.mqtt import merge_meter_data

    data = merge_meter_data(None, _day(_at(23, 59, day=1), 13.2))
    # The hardware's clock is behind: yesterday's total arrives after midnight
    data = merge_meter_data(data, _day(_at(0, 0), 13.3))
    assert data.import_day == 13.3
    data = merge_meter_data(data, _day(_at(0, 1), 0.01))
    assert data.import_day == 0.01
    # Only one reset a day: a later dip is a glitch
    data = merge_meter_data(data, _day(_at(0, 30), 0.5))
    data = merge_meter_data(data, _day(_at(1, 0), 0.0))
    assert data.import_day == 0.5


async def test_day_total_glitch_midday_ignored(hass: HomeAssistant) -> None:
    """A dip in the middle of the day is ignored."""
    from custom_components.hildebrandglow_dcc.mqtt import merge_meter_data

    data = merge_meter_data(None, _day(_at(12, 0), 8.0))
    data = merge_meter_data(data, _day(_at(12, 1), 0.0))
    assert data.import_day == 8.0


async def test_day_total_reset_after_quiet_midnight(hass: HomeAssistant) -> None:
    """A reset is taken if the feed was down over midnight."""
    from custom_components.hildebrandglow_dcc.mqtt import merge_meter_data

    data = merge_meter_data(None, _day(_at(22, 0, day=1), 12.0))
    data = merge_meter_data(data, _day(_at(9, 0), 3.0))
    assert data.import_day == 3.0


async def test_gas_register_keeps_energy_unit(
    hass: HomeAssistant, mqtt_mock, mock_client
) -> None:
    """An existing kWh gas register stays in kWh when the feed is switched on."""
    from homeassistant.components.sensor import SensorDeviceClass

    er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        f"{GAS}-meterread",
        original_device_class=SensorDeviceClass.ENERGY,
        unit_of_measurement="kWh",
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user@example.com",
        data={"username": "user@example.com", "password": "secret"},
        options={"mqtt_enabled": True, "mqtt_topic_prefix": "glow"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "glow/AABBCC/SENSOR/gasmeter", gas())
    await hass.async_block_till_done()
    state = state_of(hass, f"{GAS}-meterread")
    assert state.state == "17940.852"
    assert state.attributes["unit_of_measurement"] == "kWh"


async def test_day_total_glitch_before_reset(hass: HomeAssistant) -> None:
    """A glitch just after midnight doesn't use up the day's reset."""
    from custom_components.hildebrandglow_dcc.mqtt import merge_meter_data

    data = merge_meter_data(None, _day(_at(23, 59, day=1), 13.2))
    data = merge_meter_data(data, _day(_at(0, 0), 0.0))  # glitch
    data = merge_meter_data(data, _day(_at(0, 1), 13.2))  # yesterday's total again
    assert data.import_day == 0.0
    data = merge_meter_data(data, _day(_at(0, 2), 0.01))  # the real reset
    assert data.import_day == 0.01
    data = merge_meter_data(data, _day(_at(0, 30), 0.2))
    assert data.import_day == 0.2


async def test_units_converted(hass: HomeAssistant) -> None:
    """Registers reported in other units are converted, not mislabelled."""
    from custom_components.hildebrandglow_dcc.mqtt import parse_meter_payload

    data = parse_meter_payload(
        {
            "energy": {
                "import": {
                    "cumulative": 6613405,
                    "day": 13252,
                    "units": "Wh",
                    "cumulativevol": 100,
                    "cumulativevolunits": "ft3",
                },
                "export": {"cumulative": 2500, "units": "Wh"},
            },
            "power": {"value": 951, "units": "W"},
        },
        dt_util.utcnow(),
    )
    assert data.import_cumulative == pytest.approx(6613.405)
    assert data.import_day == pytest.approx(13.252)
    assert data.export_cumulative == pytest.approx(2.5)
    assert data.power == pytest.approx(0.951)
    assert data.volume_cumulative == pytest.approx(2.8317, rel=1e-3)


async def test_export_register_removed_when_feed_off(
    hass: HomeAssistant, mqtt_entry
) -> None:
    """The MQTT-only export register doesn't linger once the feed is off."""
    registry = er.async_get(hass)
    unique_id = f"{ELEC}-export-meterread"
    assert registry.async_get_entity_id("sensor", DOMAIN, unique_id)
    hass.config_entries.async_update_entry(
        mqtt_entry, options={"mqtt_enabled": False, "mqtt_topic_prefix": "glow"}
    )
    await hass.config_entries.async_reload(mqtt_entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get_entity_id("sensor", DOMAIN, unique_id) is None
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{ELEC}-power")
