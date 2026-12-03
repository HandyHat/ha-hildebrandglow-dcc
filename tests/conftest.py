"""Fixtures for the Hildebrand Glow (DCC) tests."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hildebrandglow_dcc.const import DOMAIN
from custom_components.hildebrandglow_dcc.glow_api import (
    CurrentReading,
    GlowDevice,
    MeterPoint,
    Resource,
    TariffHistoryEntry,
    TariffRates,
    VirtualEntity,
)

ELEC = "elec-usage"
ELEC_COST = "elec-cost"
ELEC_EXPORT = "elec-export"
GAS = "gas-usage"
GAS_COST = "gas-cost"
MPAN = "1200000000001"
MPRN = "7000000001"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable the custom integration in every test."""
    return


def _resources() -> list[Resource]:
    return [
        Resource(ELEC, "electricity.consumption", "electricity", "kWh", active=True),
        Resource(ELEC_COST, "electricity.consumption.cost", "cost", "pence"),
        Resource(ELEC_EXPORT, "electricity.export", "export", "kWh"),
        Resource(GAS, "gas.consumption", "gas", "kWh"),
        Resource(GAS_COST, "gas.consumption.cost", "gas cost", "pence"),
    ]


def _readings(resource_id, t_from, t_to, period, func):
    totals = {
        ELEC: 12.345,
        ELEC_COST: 345.6,
        ELEC_EXPORT: 1.5,
        GAS: 20.0,
        GAS_COST: 150.0,
    }
    return [(t_from, totals[resource_id])]


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Patch the API client with one serving a dual fuel account with a CAD."""
    client = MagicMock()
    now = datetime.now(UTC)
    client.authenticate = AsyncMock()
    client.get_virtual_entities = AsyncMock(
        return_value=[VirtualEntity("ve-1", "Home")]
    )
    client.get_resources = AsyncMock(return_value=_resources())
    client.get_readings = AsyncMock(side_effect=_readings)
    client.catchup = AsyncMock(return_value={})
    client.clear_cache = AsyncMock(return_value={})
    client.get_tariff = AsyncMock(
        return_value=TariffRates(rate=24.5, standing_charge=53.35)
    )
    client.get_tariff_list = AsyncMock(
        return_value=[
            TariffHistoryEntry("Fixed", datetime(2024, 1, 1, tzinfo=UTC), 24.5, 53.35)
        ]
    )

    async def current(resource_id):
        if resource_id == ELEC:
            return CurrentReading(now, 512, "W")
        return CurrentReading(now, 1.0, "kWh")

    client.get_current = AsyncMock(side_effect=current)

    async def meter_read(resource_id):
        if resource_id == ELEC:
            return CurrentReading(now, 6613405, "Wh")
        return CurrentReading(now, 1592.1, "m3")

    client.get_meter_read = AsyncMock(side_effect=meter_read)
    client.get_last_time = AsyncMock(return_value=now)
    client.get_first_time = AsyncMock(return_value=datetime(2023, 1, 1, tzinfo=UTC))
    client.get_device_for_resource = AsyncMock(
        return_value=GlowDevice("meter-dev", "SERIAL1", "meter")
    )
    client.get_meter_points = AsyncMock(
        return_value=[
            MeterPoint(MPAN, "mpan", True, None),
            MeterPoint(MPRN, "mprn", True, None),
        ]
    )

    async def point_resources(mpxn):
        return [ELEC, ELEC_COST] if mpxn == MPAN else [GAS, GAS_COST]

    client.get_meter_point_resources = AsyncMock(side_effect=point_resources)
    client.get_meter_point_inventory = AsyncMock(return_value=[])
    client.get_devices = AsyncMock(
        return_value=[GlowDevice("cad-1", "AABBCCDDEEFF", "Glow IHD")]
    )
    client.get_device_last_seen = AsyncMock(return_value=now)

    with (
        patch(
            "custom_components.hildebrandglow_dcc.GlowApiClient", return_value=client
        ),
        patch(
            "custom_components.hildebrandglow_dcc.config_flow.GlowApiClient",
            return_value=client,
        ),
    ):
        yield client


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Return a config entry using the API for everything."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Hildebrand Glow (DCC)",
        unique_id="user@example.com",
        data={"username": "user@example.com", "password": "secret"},
    )
