"""Actions for the Hildebrand Glow (DCC) integration.

Both actions address the same problem: the platform is serving readings
that look stale or wrong. Catchup asks it to pull fresh data from the DCC,
while clearing the cache makes it answer the next request from the
underlying data rather than what it cached earlier. Either way the meter's
data is then fetched again straight away.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_AREA_ID,
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    ATTR_FLOOR_ID,
    ATTR_LABEL_ID,
)
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.target import async_extract_referenced_entity_ids

try:
    from homeassistant.helpers.target import TargetSelection
except ImportError:  # older Home Assistant, such as 2025.8
    from homeassistant.helpers.target import TargetSelectorData as TargetSelection

from .const import DOMAIN, SERVICE_CATCHUP, SERVICE_CLEAR_CACHE
from .glow_api import GlowAuthError, GlowError
from .models import GlowConfigEntry, GlowMeter

_LOGGER = logging.getLogger(__name__)

TARGET_KEYS = (
    ATTR_AREA_ID,
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    ATTR_FLOOR_ID,
    ATTR_LABEL_ID,
)


def _loaded_entries(hass: HomeAssistant) -> list[GlowConfigEntry]:
    """Return the config entries that are set up."""
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
    ]


def _targets(
    hass: HomeAssistant, call: ServiceCall
) -> list[tuple[GlowConfigEntry, GlowMeter]]:
    """Resolve an action call to the meters it acts on.

    With no target the call covers every meter the integration knows about;
    otherwise the targeted devices are mapped back to their meters.
    """
    entries = _loaded_entries(hass)
    if not entries:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="not_loaded"
        )

    if not any(call.data.get(key) for key in TARGET_KEYS):
        return [
            (entry, meter) for entry in entries for meter in entry.runtime_data.meters
        ]

    # Any kind of target (device, entity, area, floor or label) is resolved
    # to the devices behind it; a meter is acted on through its device
    selected = async_extract_referenced_entity_ids(hass, TargetSelection(call.data))
    for device_id in selected.missing_devices:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_device",
            translation_placeholders={"device_id": device_id},
        )
    device_ids = set(selected.referenced_devices)
    entities = er.async_get(hass)
    for entity_id in selected.referenced | selected.indirectly_referenced:
        if (entity := entities.async_get(entity_id)) and entity.device_id:
            device_ids.add(entity.device_id)

    registry = dr.async_get(hass)
    # Which of our loaded entries own each device. Asked of the registry
    # rather than read from DeviceEntry.config_entries, which is deprecated
    # (a device now belongs to one config entry) and removed in 2027.10.
    owners: dict[str, list[GlowConfigEntry]] = {}
    for entry in entries:
        for owned in dr.async_entries_for_config_entry(registry, entry.entry_id):
            owners.setdefault(owned.id, []).append(entry)
    targets: list[tuple[GlowConfigEntry, GlowMeter]] = []
    for device_id in device_ids:
        device = registry.async_get(device_id)
        if device is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_device",
                translation_placeholders={"device_id": device_id},
            )
        identifiers = {
            identifier for domain, identifier in device.identifiers if domain == DOMAIN
        }
        for entry in owners.get(device_id, []):
            # Meter devices are identified by their resource ID; other
            # devices, such as gateways, have no meter to act on
            targets.extend(
                (entry, meter)
                for meter in entry.runtime_data.meters
                if meter.resource.id in identifiers
            )

    if not targets:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_meters"
        )
    return targets


# Readable names for the error message
ACTION_NAMES = {"catchup": "Catch up", "clear_cache": "Clear cache"}


def _resources(meter: GlowMeter, action: str) -> list[str]:
    """Return the resources an action applies to for one meter.

    The DCC catchup covers the whole meter, but each resource has a cache of
    its own, so clearing it covers the cost and export resources too.
    """
    if action != "clear_cache":
        return [meter.resource.id]
    return [
        resource.id
        for resource in (meter.resource, meter.cost_resource, meter.export_resource)
        if resource is not None
    ]


async def _async_run(hass: HomeAssistant, call: ServiceCall, action: str) -> None:
    """Call a client method for every meter the action targets."""
    failures: list[str] = []
    for entry, meter in _targets(hass, call):
        client = entry.runtime_data.client
        meter_ok = True
        for resource_id in _resources(meter, action):
            try:
                await getattr(client, action)(resource_id)
            except GlowAuthError as ex:
                _LOGGER.error("%s failed for resource %s: %s", action, resource_id, ex)
                entry.async_start_reauth(hass)
                failures.append(resource_id)
                meter_ok = False
            except GlowError as ex:
                _LOGGER.error("%s failed for resource %s: %s", action, resource_id, ex)
                failures.append(resource_id)
                meter_ok = False
            else:
                _LOGGER.debug("%s succeeded for resource %s", action, resource_id)
        if meter_ok:
            # Pick up whatever the platform now has, rather than waiting
            # for the next half-hourly window
            meter.coordinator.request_daily_refresh()
            await meter.coordinator.async_request_refresh()

    if failures:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="action_failed",
            translation_placeholders={
                "action": ACTION_NAMES[action],
                "count": str(len(failures)),
                "resources": ", ".join(failures),
            },
        )


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's actions."""

    async def handle_catchup(call: ServiceCall) -> None:
        """Ask the platform to pull the latest readings from the DCC."""
        await _async_run(hass, call, "catchup")

    async def handle_clear_cache(call: ServiceCall) -> None:
        """Drop the platform's cached data for the targeted meters."""
        await _async_run(hass, call, "clear_cache")

    hass.services.async_register(DOMAIN, SERVICE_CATCHUP, handle_catchup)
    hass.services.async_register(DOMAIN, SERVICE_CLEAR_CACHE, handle_clear_cache)
