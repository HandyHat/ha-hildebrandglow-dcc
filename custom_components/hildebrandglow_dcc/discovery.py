"""Discover the meters, meter points and gateways on a Glow account.

Runs once when the config entry is set up. The resource walk is required:
if it fails the setup is retried, rather than coming up with meters
missing. The hardware-only endpoints are probed, and accounts where they
are not supported simply get no entities for them.
"""

from __future__ import annotations

import logging

from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .const import (
    COST_CLASSIFIERS,
    DOMAIN,
    ELECTRICITY_EXPORT,
    ELECTRICITY_USAGE,
    USAGE_CLASSIFIERS,
)
from .glow_api import GlowApiClient, GlowApiError, GlowAuthError, GlowError
from .helpers import (
    ENERGY_UNITS,
    MALFORMED_RESPONSE_ERRORS,
    UNSUPPORTED_STATUSES,
    normalise_unit,
    probe_call,
)
from .models import GlowGateway, GlowMeter, GlowMeterPoint

_LOGGER = logging.getLogger(__name__)


async def _required(coro, description: str):
    """Await a call that the setup cannot do without."""
    try:
        return await coro
    except GlowAuthError as ex:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from ex
    except (GlowError, *MALFORMED_RESPONSE_ERRORS) as ex:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="setup_failed",
            translation_placeholders={"step": description, "error": str(ex)},
        ) from ex


async def async_discover_meters(
    client: GlowApiClient, mqtt_mode: bool
) -> list[GlowMeter]:
    """Walk the account's virtual entities and build its meters."""
    meters: list[GlowMeter] = []
    virtual_entities = await _required(
        client.get_virtual_entities(), "GET to virtualentity"
    )

    for virtual_entity in virtual_entities:
        description = f"GET to virtualentity/{virtual_entity.id}/resources"
        try:
            resources = await _required(
                client.get_resources(virtual_entity.id), description
            )
        except ConfigEntryNotReady as ex:
            # A home the API will never serve, e.g. an old one left on the
            # account, mustn't keep the others from loading. An outage
            # still retries the setup, so that no meters go missing
            cause = ex.__cause__
            if not (
                isinstance(cause, GlowApiError) and cause.status in UNSUPPORTED_STATUSES
            ):
                raise
            _LOGGER.warning(
                "Skipping virtual entity %s (%s): %s",
                virtual_entity.id,
                virtual_entity.name,
                cause,
            )
            continue
        # Meters are scoped to a single virtual entity so that a cost
        # resource is never paired with a meter belonging to another home
        by_classifier: dict[str, GlowMeter] = {}
        for resource in resources:
            if resource.active is False:
                _LOGGER.debug(
                    "Resource %s (%s) is marked inactive by the API; its "
                    "sensors may not receive data",
                    resource.id,
                    resource.classifier,
                )
            if resource.classifier in USAGE_CLASSIFIERS:
                meter = GlowMeter(resource=resource, virtual_entity=virtual_entity)
                by_classifier[resource.classifier] = meter
                meters.append(meter)

        for resource in resources:
            if resource.classifier in COST_CLASSIFIERS:
                meter = by_classifier.get(resource.classifier.removesuffix(".cost"))
                if meter is None:
                    _LOGGER.error(
                        "No matching usage resource found for %s (id: %s). "
                        "Please open an issue",
                        resource.classifier,
                        resource.id,
                    )
                    continue
                meter.cost_resource = resource
            elif resource.classifier == ELECTRICITY_EXPORT:
                meter = by_classifier.get(ELECTRICITY_USAGE)
                if meter is None:
                    _LOGGER.debug(
                        "Export resource %s has no electricity meter to "
                        "attach to; skipping it",
                        resource.id,
                    )
                    continue
                meter.export_resource = resource

    for meter in meters:
        await _probe_meter(client, meter, mqtt_mode)
    return meters


async def _probe_meter(
    client: GlowApiClient, meter: GlowMeter, mqtt_mode: bool
) -> None:
    """Probe the optional endpoints for one meter."""
    resource_id = meter.resource.id

    # Record the meter's own number on the device when the API can report
    # which physical meter sources this resource
    device = await probe_call(
        client.get_device_for_resource(resource_id),
        f"device probe for resource {resource_id}",
    )
    if device is not None and device.hardware_id:
        meter.serial_number = device.hardware_id

    # How far back the platform holds history. This never moves, so it is
    # fetched once here and carried as an attribute
    meter.first_time = await probe_call(
        client.get_first_time(resource_id),
        f"first-time probe for resource {resource_id}",
    )

    if mqtt_mode:
        # The live data comes from the MQTT feed instead
        return

    # Live power draw, electricity only. Without a CAD the endpoint echoes
    # the latest stored reading, which is an energy figure rather than a
    # power one, so an energy unit is what rules the sensor out. A missing
    # unit is not: the API does not always report one, and this endpoint
    # still returns live watts when it doesn't
    if meter.is_electricity:
        current = await probe_call(
            client.get_current(resource_id),
            f"current reading probe for resource {resource_id}",
        )
        if current is not None and normalise_unit(current.units) not in ENERGY_UNITS:
            meter.current = current
        else:
            _LOGGER.debug(
                "No live power data for resource %s (units: %s); "
                "skipping the power sensor",
                resource_id,
                getattr(current, "units", None),
            )

    # Cumulative meter register, only reported when the account has an IHD/CAD
    meter.meter_read = await probe_call(
        client.get_meter_read(resource_id),
        f"meter read probe for resource {resource_id}",
    )
    if meter.meter_read is None:
        _LOGGER.debug(
            "No meter register data for resource %s; skipping the meter reading sensor",
            resource_id,
        )


async def async_discover_meter_points(
    client: GlowApiClient, meters: list[GlowMeter]
) -> list[GlowMeterPoint]:
    """Find the account's meter points (MPAN/MPRN) and match them to meters.

    Also fills in each meter's meter point number, which routes the MQTT
    feed, and its serial number when the device lookup couldn't.
    """
    result: list[GlowMeterPoint] = []
    points = (
        await probe_call(client.get_meter_points(), "meter point verification probe")
        or []
    )

    for point in points:
        # Attach to the right meter via the API's own mapping of meter point
        # to resources, falling back to the supply type when the account
        # only has one meter of that kind
        resource_ids = (
            await probe_call(
                client.get_meter_point_resources(point.mpxn),
                f"resources probe for meter point {point.mpxn}",
            )
            or []
        )
        meter = next((m for m in meters if m.resource.id in resource_ids), None)
        supply = {"mpan": "electricity", "mprn": "gas"}.get(point.kind)
        if meter is None and supply is not None:
            candidates = [m for m in meters if m.supply == supply]
            if len(candidates) == 1:
                meter = candidates[0]

        inventory = (
            await probe_call(
                client.get_meter_point_inventory(point.mpxn),
                f"inventory probe for meter point {point.mpxn}",
            )
            or []
        )

        if meter is not None:
            meter.mpxn = point.mpxn
            if meter.serial_number is None:
                wanted = "ESME" if meter.is_electricity else "GSME"
                for entry in inventory:
                    if entry.get("DeviceType") == wanted and entry.get("EUI"):
                        meter.serial_number = str(entry["EUI"])
                        break

        result.append(GlowMeterPoint(point=point, inventory=inventory, meter=meter))

    return result


async def async_discover_gateways(client: GlowApiClient) -> list[GlowGateway]:
    """Find the Glow IHD/CAD devices that report packet timestamps.

    Devices that never do, such as the meters themselves on DCC-only
    accounts, are skipped.
    """
    gateways: list[GlowGateway] = []
    devices = await probe_call(client.get_devices(), "GET to device") or []
    for device in devices:
        last_seen = await probe_call(
            client.get_device_last_seen(device.id),
            f"status probe for device {device.id}",
        )
        if last_seen is None:
            _LOGGER.debug(
                "Device %s (%s) reports no packet timestamps; "
                "skipping the connectivity sensor",
                device.id,
                device.description,
            )
            continue
        gateways.append(GlowGateway(device=device))
    return gateways
