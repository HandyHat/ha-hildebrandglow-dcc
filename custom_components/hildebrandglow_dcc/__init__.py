"""The Hildebrand Glow (DCC) integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_MQTT_ENABLED,
    CONF_MQTT_TOPIC_PREFIX,
    DEFAULT_MQTT_TOPIC_PREFIX,
    DOMAIN,
)
from .coordinator import (
    GlowAccountCoordinator,
    GlowMeterCoordinator,
    GlowPowerCoordinator,
)
from .discovery import (
    async_discover_gateways,
    async_discover_meter_points,
    async_discover_meters,
)
from .glow_api import GlowApiClient, GlowAuthError, GlowError
from .models import GlowConfigEntry, GlowRuntimeData
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration's actions, which outlive any one entry."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: GlowConfigEntry) -> bool:
    """Set up Hildebrand Glow (DCC) from a config entry."""
    client = GlowApiClient(
        async_get_clientsession(hass),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
    )
    # The client re-authenticates by itself when the token approaches its
    # 7 day expiry, so this also validates that the stored credentials
    # still work
    try:
        await client.authenticate()
    except GlowAuthError as ex:
        # Bad credentials will never fix themselves, so prompt for
        # re-authentication instead of retrying the setup forever
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from ex
    except GlowError as ex:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="setup_failed",
            translation_placeholders={"step": "authentication", "error": str(ex)},
        ) from ex

    mqtt_mode: bool = entry.options.get(CONF_MQTT_ENABLED, False)
    if mqtt_mode:
        # Imported here so that the MQTT integration is only loaded for
        # entries that use it
        from homeassistant.components import mqtt  # pylint: disable=import-outside-toplevel

        if not await mqtt.async_wait_for_mqtt_client(hass):
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="mqtt_unavailable"
            )

    meters = await async_discover_meters(client, mqtt_mode)
    meter_points = await async_discover_meter_points(client, meters)
    gateways = await async_discover_gateways(client)

    runtime = GlowRuntimeData(
        client=client,
        meters=meters,
        meter_points=meter_points,
        gateways=gateways,
    )
    entry.runtime_data = runtime

    for meter in meters:
        meter.coordinator = GlowMeterCoordinator(hass, entry, client, meter, mqtt_mode)
        await _async_first_refresh(meter.coordinator)
        if meter.current is not None:
            meter.power_coordinator = GlowPowerCoordinator(hass, entry, client, meter)
            # Seed with the probed reading so the sensor has a value at once
            meter.power_coordinator.async_set_updated_data(meter.current)

    if gateways or meter_points:
        runtime.account_coordinator = GlowAccountCoordinator(
            hass,
            entry,
            client,
            gateways,
            {mp.point.mpxn: mp.point for mp in meter_points},
        )
        await _async_first_refresh(runtime.account_coordinator)

    if mqtt_mode:
        # pylint: disable-next=import-outside-toplevel
        from .mqtt import GlowMqttCoordinator, GlowMqttFeed

        for meter in meters:
            meter.mqtt_coordinator = GlowMqttCoordinator(hass, entry, meter)
        feed = GlowMqttFeed(
            hass,
            entry.options.get(CONF_MQTT_TOPIC_PREFIX, DEFAULT_MQTT_TOPIC_PREFIX),
            meters,
        )
        entry.async_on_unload(await feed.async_subscribe())
        runtime.mqtt_feed = feed

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_first_refresh(coordinator: DataUpdateCoordinator[Any]) -> None:
    """Run a coordinator's first update without making it a condition of setup.

    The account was reached moments ago during discovery, so a failure here
    is specific to one meter, e.g. an inactive resource. That meter's
    entities start unavailable and recover on a later update, rather than
    the whole account staying unloaded. Rejected credentials still fail
    the setup, so that re-authentication is asked for.
    """
    await coordinator.async_refresh()
    if isinstance(coordinator.last_exception, ConfigEntryAuthFailed):
        raise coordinator.last_exception


async def async_unload_entry(hass: HomeAssistant, entry: GlowConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: GlowConfigEntry, device: DeviceEntry
) -> bool:
    """Allow a device to be removed once the account no longer has it."""
    if entry.state is not ConfigEntryState.LOADED:
        # Without a loaded account there's no telling what it still has
        return False
    runtime = entry.runtime_data
    current = {meter.resource.id for meter in runtime.meters}
    current.update(gateway.device.id for gateway in runtime.gateways)
    current.update(f"meterpoint-{mp.point.mpxn}" for mp in runtime.meter_points)
    return not any(
        domain == DOMAIN and identifier in current
        for domain, identifier in device.identifiers
    )
