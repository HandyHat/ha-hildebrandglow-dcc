"""Diagnostics support for the Hildebrand Glow (DCC) integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .models import GlowConfigEntry

# Account credentials and anything that identifies the home or its meters
TO_REDACT = {
    CONF_PASSWORD,
    CONF_USERNAME,
    "mpan",
    "mprn",
    "mpxn",
    "serial_number",
    "hardware_id",
    "hardware_ids",
    "EUI",
    "eui",
    "ethmac",
    "supplier",
    "name",
}


def _redact_topic(topic: str) -> str:
    """Hide the device ID segment of a {prefix}/{device}/SENSOR/... topic."""
    parts = topic.split("/")
    if len(parts) >= 4:
        parts[-3] = "**REDACTED**"
    return "/".join(parts)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: GlowConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    runtime = entry.runtime_data
    meters = []
    for meter in runtime.meters:
        info: dict[str, Any] = {
            "resource": asdict(meter.resource),
            "cost_resource": asdict(meter.cost_resource)
            if meter.cost_resource
            else None,
            "export_resource": (
                asdict(meter.export_resource) if meter.export_resource else None
            ),
            "serial_number": meter.serial_number,
            "mpxn": meter.mpxn,
            "has_power": meter.power_coordinator is not None,
            "has_meter_read": meter.meter_read is not None,
            "first_time": meter.first_time,
            "last_update_success": meter.coordinator.last_update_success,
            "data": asdict(meter.coordinator.data) if meter.coordinator.data else None,
        }
        if meter.mqtt_coordinator is not None:
            data = meter.mqtt_coordinator.data
            info["mqtt_data"] = asdict(data) if data else None
        meters.append(info)

    account = runtime.account_coordinator
    return async_redact_data(
        {
            "entry": {
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            "meters": meters,
            "meter_points": [
                {
                    "point": asdict(meter_point.point),
                    "inventory": meter_point.inventory,
                    "meter_resource": (
                        meter_point.meter.resource.id if meter_point.meter else None
                    ),
                }
                for meter_point in runtime.meter_points
            ],
            "gateways": [asdict(gateway.device) for gateway in runtime.gateways],
            "account": (
                {
                    "last_seen": account.data.last_seen,
                    # Keyed by meter point number, so list the values instead
                    "meter_points": [
                        asdict(point) for point in account.data.meter_points.values()
                    ],
                }
                if account and account.data
                else None
            ),
            "mqtt": (
                {
                    "topic": runtime.mqtt_feed.topic,
                    # The topics carry the hardware's MAC address
                    "last_payloads": [
                        {"topic": _redact_topic(topic), "payload": payload}
                        for topic, payload in runtime.mqtt_feed.last_payloads.items()
                    ],
                }
                if runtime.mqtt_feed
                else None
            ),
        },
        TO_REDACT,
    )
