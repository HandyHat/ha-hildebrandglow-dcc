"""Shared helpers for the Hildebrand Glow (DCC) integration."""

from __future__ import annotations

from collections.abc import Coroutine
import logging
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import UnitOfEnergy, UnitOfPower, UnitOfVolume
from homeassistant.exceptions import ConfigEntryAuthFailed

from .const import DOMAIN
from .glow_api import GlowApiError, GlowAuthError, GlowError

_LOGGER = logging.getLogger(__name__)

# What the API client's parsers raise when a response isn't shaped as
# documented. Treated like any other failed call, so that one odd response
# costs that call's data rather than the whole update or the setup
MALFORMED_RESPONSE_ERRORS = (
    AttributeError,
    IndexError,
    KeyError,
    TypeError,
    ValueError,
)

# Statuses that mean this account will never serve the endpoint, as opposed
# to a rate limit or an outage that will have cleared by the next attempt
UNSUPPORTED_STATUSES = (400, 401, 403, 404, 405, 501)

# The API reports the unit alongside instantaneous and register readings,
# and is not consistent about which one it uses: meter registers come back
# in Wh on some meters and kWh on others. The reported unit is therefore
# always honoured rather than assumed
ENERGY_UNITS = {
    "wh": UnitOfEnergy.WATT_HOUR,
    "kwh": UnitOfEnergy.KILO_WATT_HOUR,
    "mwh": UnitOfEnergy.MEGA_WATT_HOUR,
}
VOLUME_UNITS = {
    "m3": UnitOfVolume.CUBIC_METERS,
    "m³": UnitOfVolume.CUBIC_METERS,
    "ft3": UnitOfVolume.CUBIC_FEET,
    "ft³": UnitOfVolume.CUBIC_FEET,
}
POWER_UNITS = {
    "w": UnitOfPower.WATT,
    "kw": UnitOfPower.KILO_WATT,
}


def normalise_unit(units: str | None) -> str:
    """Return an API unit string in the form used by the lookup tables."""
    return (units or "").strip().lower()


def reading_unit(units: str | None) -> tuple[SensorDeviceClass | None, str | None]:
    """Map a unit reported by the API to a device class and a HA unit.

    Returns (None, None) for a unit that isn't recognised, so the caller
    can surface the raw value rather than mislabelling it.
    """
    key = normalise_unit(units)
    if key in ENERGY_UNITS:
        return SensorDeviceClass.ENERGY, ENERGY_UNITS[key]
    if key in VOLUME_UNITS:
        return SensorDeviceClass.GAS, VOLUME_UNITS[key]
    return None, None


async def probe_call(coro: Coroutine[Any, Any, Any], description: str) -> Any:
    """Await an API call for a feature that may not exist on this account.

    The hardware-only endpoints (instantaneous readings, meter registers,
    device status) fail for accounts without Glow hardware, which is
    expected and logged at debug level only.

    A transient failure is different, and is logged as a warning: probes
    run once at startup, so treating an outage or a rate limit as "not
    supported" would drop the entity until the integration is reloaded.
    """
    try:
        result = await coro
    except GlowAuthError as ex:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from ex
    except GlowApiError as ex:
        if ex.status in UNSUPPORTED_STATUSES:
            _LOGGER.debug("Skipping %s: not available on this account", description)
        else:
            _LOGGER.warning(
                "Could not complete %s: %s. If an entity is missing, reload "
                "the integration once the API is responding again",
                description,
                ex,
            )
        return None
    except GlowError as ex:
        _LOGGER.warning(
            "Could not complete %s: %s. If an entity is missing, reload the "
            "integration once the API is responding again",
            description,
            ex,
        )
        return None
    except MALFORMED_RESPONSE_ERRORS as ex:
        _LOGGER.warning(
            "Unexpected response during %s: %r. Please open an issue if this "
            "keeps happening",
            description,
            ex,
        )
        return None
    _LOGGER.debug("Successful %s", description)
    return result
