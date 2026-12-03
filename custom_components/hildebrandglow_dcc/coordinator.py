"""Data update coordinators for the Hildebrand Glow (DCC) integration.

Every API call the entities depend on goes through one of these, so that a
rejected token starts Home Assistant's re-authentication flow and the
entities share each request rather than polling the API one by one.
"""

from __future__ import annotations

from collections.abc import Coroutine
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    ACCOUNT_SCAN_INTERVAL,
    DOMAIN,
    METER_SCAN_INTERVAL,
    POWER_SCAN_INTERVAL,
)
from .glow_api import (
    CurrentReading,
    GlowApiClient,
    GlowApiError,
    GlowAuthError,
    GlowError,
    MeterPoint,
    Resource,
    TariffHistoryEntry,
    TariffRates,
)
from .helpers import MALFORMED_RESPONSE_ERRORS
from .models import GlowConfigEntry, GlowGateway, GlowMeter

_LOGGER = logging.getLogger(__name__)


def should_update() -> bool:
    """Check if time is between 0-5 or 30-35 minutes past the hour.

    The DCC data is published half-hourly, so these are the only windows in
    which a request can return anything new.
    """
    minutes = dt_util.now().minute
    return (0 <= minutes <= 5) or (30 <= minutes <= 35)


def current_window() -> tuple | None:
    """Return the half-hourly window the time is in, or None outside them."""
    if not should_update():
        return None
    now = dt_util.now()
    return (now.date(), now.hour, now.minute // 30)


class _Calls:
    """Run API calls for one update, keeping count of the ones that failed.

    A rejected token is raised as ConfigEntryAuthFailed, which makes Home
    Assistant start a re-authentication flow. Any other failure is
    recorded and swallowed, so that one endpoint misbehaving does not cost
    the data from the others.
    """

    def __init__(self) -> None:
        """Start with no calls made."""
        self.made = 0
        self.failed = 0
        self.last_error: GlowError | None = None

    async def __call__(self, coro: Coroutine[Any, Any, Any], description: str):
        """Await one call, returning (succeeded, result)."""
        self.made += 1
        try:
            result = await coro
        except GlowAuthError as ex:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
            ) from ex
        except GlowError as ex:
            self.failed += 1
            self.last_error = ex
            _LOGGER.debug("Failed %s: %s", description, ex)
            return False, None
        except MALFORMED_RESPONSE_ERRORS as ex:
            self.failed += 1
            self.last_error = GlowApiError(f"unexpected response: {ex!r}")
            _LOGGER.warning("Unexpected response during %s: %r", description, ex)
            return False, None
        _LOGGER.debug("Successful %s", description)
        return True, result

    @property
    def all_failed(self) -> bool:
        """Return whether every call made in this update failed."""
        return self.made > 0 and self.failed == self.made


@dataclass
class MeterData:
    """The latest values polled from the API for one meter."""

    # Totals for the day in the resource's base unit (kWh, or pence for cost)
    usage: float | None = None
    cost: float | None = None
    export: float | None = None
    # Start of the day the cost covers, published as the cost's last_reset
    cost_day_start: datetime | None = None
    rates: TariffRates | None = None
    tariff_history: list[TariffHistoryEntry] = field(default_factory=list)
    last_time: datetime | None = None
    meter_read: CurrentReading | None = None


async def _daily_total(
    calls: _Calls, client: GlowApiClient, resource: Resource, t_from, t_to
) -> tuple[bool, float | None]:
    """Fetch the total of a resource for the day starting at t_from."""
    _LOGGER.debug(
        "Get readings from %s to %s for %s", t_from, t_to, resource.classifier
    )
    ok, readings = await calls(
        client.get_readings(resource.id, t_from, t_to, "P1D", "sum"),
        f"readings for resource {resource.id}",
    )
    if not ok:
        return False, None
    if not readings:
        _LOGGER.debug("No readings returned for resource id %s", resource.id)
        return True, None
    # The API can split the requested day across two buckets around a DST change
    return True, float(sum(value for _, value in readings[:2]))


class GlowMeterCoordinator(DataUpdateCoordinator[MeterData]):
    """Poll the DCC data, tariff and diagnostics of a single meter."""

    config_entry: GlowConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: GlowConfigEntry,
        client: GlowApiClient,
        meter: GlowMeter,
        mqtt_mode: bool,
    ) -> None:
        """Initialize the coordinator for one meter."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{meter.name} ({meter.resource.id})",
            update_interval=METER_SCAN_INTERVAL,
        )
        self.client = client
        self.meter = meter
        # With the MQTT feed on, usage, tariff rates and the meter register
        # come from the feed, so the API is only asked for the rest
        self.mqtt_mode = mqtt_mode
        self._daily_ok = False
        self._warned_no_tariff = False
        # Start empty rather than None, so that a meter whose first update
        # fails still gets its entities, unavailable until an update works
        self.data = MeterData()

    def request_daily_refresh(self) -> None:
        """Make the next update fetch the DCC data whatever the time."""
        self._daily_ok = False

    async def _async_update_data(self) -> MeterData:
        """Fetch the data that may have changed since the last update."""
        data = replace(self.data)
        calls = _Calls()

        # The DCC data only changes half-hourly. A failed fetch is retried
        # on the next update rather than waiting for the next window
        if not self._daily_ok or should_update():
            self._daily_ok = await self._update_daily(calls, data)

        ok, last_time = await calls(
            self.client.get_last_time(self.meter.resource.id),
            f"last-time for resource {self.meter.resource.id}",
        )
        if ok and last_time is not None:
            data.last_time = last_time

        if not self.mqtt_mode and self.meter.meter_read is not None:
            ok, reading = await calls(
                self.client.get_meter_read(self.meter.resource.id),
                f"meter read for resource {self.meter.resource.id}",
            )
            if ok and reading is not None:
                data.meter_read = reading

        if calls.all_failed:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={
                    "name": self.meter.name,
                    "error": str(calls.last_error),
                },
            )
        return data

    async def _update_daily(self, calls: _Calls, data: MeterData) -> bool:
        """Fetch today's totals and tariff, returning whether it worked.

        A transient failure keeps the previous value of whatever failed.
        """
        client = self.client
        meter = self.meter
        # Every time here comes from dt_util so that it follows the timezone
        # configured in Home Assistant. A plain datetime.now() would follow
        # the timezone of the host instead, which differs from it on a
        # container install and would shift the day boundary
        now = dt_util.now()
        # Before 01:06 the previous day's data is still being completed.
        # Should only need to be before 00:36, but gas data can be 30
        # minutes behind electricity data
        if now.time() <= time(1, 5):
            _LOGGER.debug("Fetching yesterday's data")
            # The whole of yesterday, not just up to this time of day
            day_start = dt_util.start_of_local_day(now - timedelta(days=1))
            t_to = dt_util.start_of_local_day(now) - timedelta(seconds=1)
        else:
            day_start = dt_util.start_of_local_day(now)
            t_to = now.replace(second=0, microsecond=0)
        # The query starts from the same instant that the cost sensor
        # reports as its last_reset, so the total and the boundary it is
        # measured from can never disagree

        # Tell Hildebrand to pull the latest DCC data. The pull covers the
        # whole meter, so the cost and export resources don't need it too
        await calls(
            client.catchup(meter.resource.id),
            f"catchup for resource {meter.resource.id}",
        )

        readings_ok = []
        targets: list[tuple[str, Resource]] = []
        if not self.mqtt_mode:
            targets.append(("usage", meter.resource))
        if meter.cost_resource is not None:
            targets.append(("cost", meter.cost_resource))
        if meter.export_resource is not None:
            targets.append(("export", meter.export_resource))
        for attr, resource in targets:
            ok, total = await _daily_total(calls, client, resource, day_start, t_to)
            readings_ok.append(ok)
            if ok and total is not None:
                setattr(data, attr, total)
                if attr == "cost":
                    data.cost_day_start = day_start

        if not self.mqtt_mode:
            ok, rates = await calls(
                client.get_tariff(meter.resource.id),
                f"tariff for resource {meter.resource.id}",
            )
            if ok and rates is not None:
                data.rates = rates
            elif ok and data.rates is None and not self._warned_no_tariff:
                self._warned_no_tariff = True
                _LOGGER.warning(
                    "No tariff data returned by the Glow API for the %s meter "
                    "(id: %s). If you don't see tariff data for this meter in "
                    "the Bright app, please disable the associated rate and "
                    "standing charge sensors",
                    meter.supply,
                    meter.resource.id,
                )

        if meter.cost_resource is not None:
            ok, history = await calls(
                client.get_tariff_list(meter.cost_resource.id),
                f"tariff list for resource {meter.cost_resource.id}",
            )
            if ok and history:
                data.tariff_history = history

        # One resource the API keeps refusing, such as an export resource it
        # doesn't serve, mustn't make every update repeat the catchup; only
        # retry outside the window when none of the totals came back
        return not readings_ok or any(readings_ok)


class GlowPowerCoordinator(DataUpdateCoordinator[CurrentReading]):
    """Poll the live power draw reported by Glow hardware."""

    config_entry: GlowConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: GlowConfigEntry,
        client: GlowApiClient,
        meter: GlowMeter,
    ) -> None:
        """Initialize the power coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{meter.name} power ({meter.resource.id})",
            update_interval=POWER_SCAN_INTERVAL,
        )
        self.client = client
        self.meter = meter

    async def _async_update_data(self) -> CurrentReading:
        """Fetch the latest instantaneous reading."""
        calls = _Calls()
        ok, reading = await calls(
            self.client.get_current(self.meter.resource.id),
            f"current reading for resource {self.meter.resource.id}",
        )
        if ok and reading is not None:
            return reading
        if self.data is not None and ok:
            # The API answered but had nothing new; staleness is handled by
            # the sensor's availability check
            return self.data
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="update_failed",
            translation_placeholders={
                "name": self.meter.name,
                "error": str(calls.last_error or "no current reading"),
            },
        )


@dataclass
class AccountData:
    """Account-wide state: gateway activity and meter point consent."""

    last_seen: dict[str, datetime] = field(default_factory=dict)
    meter_points: dict[str, MeterPoint] = field(default_factory=dict)


class GlowAccountCoordinator(DataUpdateCoordinator[AccountData]):
    """Poll gateway activity and the verification state of meter points."""

    config_entry: GlowConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: GlowConfigEntry,
        client: GlowApiClient,
        gateways: list[GlowGateway],
        meter_points: dict[str, MeterPoint],
    ) -> None:
        """Initialize the coordinator with the state probed during setup."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="account",
            update_interval=ACCOUNT_SCAN_INTERVAL,
        )
        self.client = client
        self.gateways = gateways
        # The meter points were fetched moments ago during setup. Consent
        # changes are rare, so they are fetched once per half-hourly window
        self._points_ok = bool(meter_points)
        self._points_window = current_window()
        self.data = AccountData(meter_points=dict(meter_points))

    async def _async_update_data(self) -> AccountData:
        """Fetch the latest gateway timestamps, and meter points when due."""
        data = replace(
            self.data,
            last_seen=dict(self.data.last_seen),
            meter_points=dict(self.data.meter_points),
        )
        calls = _Calls()

        for gateway in self.gateways:
            ok, last_seen = await calls(
                self.client.get_device_last_seen(gateway.device.id),
                f"status for device {gateway.device.id}",
            )
            # A transient failure keeps the previous timestamp, so the
            # connectivity sensor naturally turns off once it goes stale
            if ok and last_seen is not None:
                data.last_seen[gateway.device.id] = last_seen

        window = current_window()
        if data.meter_points and (
            not self._points_ok
            or (window is not None and window != self._points_window)
        ):
            ok, points = await calls(
                self.client.get_meter_points(), "meter point verification"
            )
            self._points_ok = ok
            if ok:
                self._points_window = window
            for point in points or []:
                if point.mpxn in data.meter_points:
                    data.meter_points[point.mpxn] = point

        if calls.all_failed:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={
                    "name": "account",
                    "error": str(calls.last_error),
                },
            )
        return data
