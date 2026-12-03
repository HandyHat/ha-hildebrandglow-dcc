"""Tests for setting up the integration and its entities."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.hildebrandglow_dcc.const import DOMAIN
from custom_components.hildebrandglow_dcc.glow_api import (
    GlowAuthError,
    GlowConnectionError,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import ELEC, ELEC_COST, ELEC_EXPORT, GAS, GAS_COST, MPAN


def state_of(hass: HomeAssistant, unique_id: str, platform: str = "sensor"):
    """Return the state of the entity with a unique ID."""
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    assert entity_id is not None, unique_id
    return hass.states.get(entity_id)


async def test_api_mode(hass: HomeAssistant, mock_client, config_entry) -> None:
    """Every sensor is created from the API with the existing unique IDs."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    assert state_of(hass, ELEC).state == "12.35"
    assert state_of(hass, ELEC).attributes["friendly_name"] == (
        "Home smart electricity meter Usage (today)"
    )
    assert state_of(hass, GAS).state == "20.0"
    assert state_of(hass, ELEC_COST).state == "3.46"
    assert state_of(hass, ELEC_COST).attributes["last_reset"]
    assert state_of(hass, GAS_COST).state == "1.5"
    assert state_of(hass, ELEC_EXPORT).state == "1.5"
    assert state_of(hass, f"{ELEC}-rate").state == "0.245"
    assert state_of(hass, f"{ELEC}-tariff").state == "0.5335"
    assert state_of(hass, f"{ELEC}-power").state == "512"
    # Registered in Wh, shown in kWh
    assert float(state_of(hass, f"{ELEC}-meterread").state) == 6613.405
    assert state_of(hass, f"{GAS}-meterread").attributes["unit_of_measurement"] == "m³"
    assert state_of(hass, f"{ELEC_COST}-tariff-history").state == "Fixed"
    assert state_of(hass, f"{ELEC}-last-time").state not in (None, STATE_UNAVAILABLE)
    assert state_of(hass, f"meterpoint-{MPAN}").state == MPAN
    assert state_of(hass, "cad-1-connectivity", "binary_sensor").state == "on"
    # No live power for gas
    assert (
        er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{GAS}-power") is None
    )

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_retries_when_api_down(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """A failed resource walk retries the setup instead of losing meters."""
    mock_client.get_virtual_entities.side_effect = GlowConnectionError("down")
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_bad_credentials_start_reauth(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """Rejected credentials at setup start a re-authentication flow."""
    mock_client.authenticate.side_effect = GlowAuthError("nope")
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == SOURCE_REAUTH for flow in flows)


async def test_token_rejected_during_update_starts_reauth(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """A token rejected by a coordinator update starts re-authentication."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_client.get_last_time.side_effect = GlowAuthError("expired")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == SOURCE_REAUTH for flow in flows)


async def test_partial_failure_keeps_values(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """One endpoint failing doesn't make the meter's sensors unavailable."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_client.get_meter_read.side_effect = GlowConnectionError("blip")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert state_of(hass, ELEC).state == "12.35"
    assert float(state_of(hass, f"{ELEC}-meterread").state) == 6613.405


async def test_actions(hass: HomeAssistant, mock_client, config_entry) -> None:
    """The catchup action covers every meter and refreshes their data."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    mock_client.catchup.reset_mock()
    mock_client.get_readings.reset_mock()

    await hass.services.async_call(DOMAIN, "catchup", {}, blocking=True)
    await hass.async_block_till_done()
    called = {call.args[0] for call in mock_client.catchup.call_args_list}
    assert {ELEC, GAS} <= called
    assert mock_client.get_readings.called

    await hass.services.async_call(DOMAIN, "clear_cache", {}, blocking=True)
    # Usage, cost and export resources all have caches of their own
    assert mock_client.clear_cache.call_count == 5


async def test_diagnostics_redacts(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """Diagnostics leave out the credentials and meter point numbers."""
    from custom_components.hildebrandglow_dcc.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    result = await async_get_config_entry_diagnostics(hass, config_entry)
    text = repr(result)
    assert "secret" not in text
    assert "user@example.com" not in text
    assert MPAN not in text
    assert "SERIAL1" not in text


async def test_account_without_hardware(
    hass: HomeAssistant, mock_client, config_entry: MockConfigEntry
) -> None:
    """Accounts without a CAD get no hardware entities and no errors."""
    from custom_components.hildebrandglow_dcc.glow_api import GlowApiError

    mock_client.get_current = AsyncMock(side_effect=GlowApiError("no", status=404))
    mock_client.get_meter_read = AsyncMock(side_effect=GlowApiError("no", status=404))
    mock_client.get_devices = AsyncMock(return_value=[])
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{ELEC}-power") is None
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{ELEC}-meterread") is None
    assert state_of(hass, ELEC).state == "12.35"


async def test_meter_point_without_type(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """A meter point with no type gets a generic name and isn't guessed as gas."""
    from custom_components.hildebrandglow_dcc.glow_api import MeterPoint

    mock_client.get_meter_points.return_value = [MeterPoint("999", "mpxn", None, None)]
    mock_client.get_meter_point_resources.side_effect = None
    mock_client.get_meter_point_resources.return_value = []
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    state = state_of(hass, "meterpoint-999")
    assert state.state == "999"
    assert state.attributes["friendly_name"] == "Meter point 999 Meter point"


async def test_unserved_export_does_not_repeat_catchup(
    hass: HomeAssistant, mock_client, config_entry, freezer
) -> None:
    """A resource the API refuses doesn't make every update repeat the catchup."""
    from custom_components.hildebrandglow_dcc.glow_api import GlowApiError

    async def readings(resource_id, *args):
        if resource_id == ELEC_EXPORT:
            raise GlowApiError("no", status=404)
        return [(args[0], 1.0)]

    mock_client.get_readings.side_effect = readings
    # Outside the half-hourly windows
    freezer.move_to("2026-01-02 12:10:00-08:00")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    mock_client.catchup.reset_mock()

    freezer.tick(timedelta(minutes=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    mock_client.catchup.assert_not_called()


async def test_one_failing_meter_does_not_block_setup(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """A meter whose endpoints all fail still lets the others load."""
    from custom_components.hildebrandglow_dcc.glow_api import GlowApiError

    def broken_for_gas(original):
        async def call(resource_id, *args):
            if resource_id in (GAS, GAS_COST):
                raise GlowApiError("gone", status=404)
            return await original(resource_id, *args)

        return call

    for name in (
        "catchup",
        "get_readings",
        "get_tariff",
        "get_last_time",
        "get_meter_read",
    ):
        mock = getattr(mock_client, name)
        original = AsyncMock(
            side_effect=mock.side_effect, return_value=mock.return_value
        )
        mock.side_effect = broken_for_gas(original)
    mock_client.get_tariff_list.side_effect = GlowApiError("gone", status=404)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert state_of(hass, ELEC).state == "12.35"
    assert state_of(hass, GAS).state == STATE_UNAVAILABLE


async def test_unserved_virtual_entity_skipped(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """A home the API refuses is skipped, but an outage retries the setup."""
    from custom_components.hildebrandglow_dcc.glow_api import (
        GlowApiError,
        VirtualEntity,
    )

    from .conftest import _resources

    mock_client.get_virtual_entities.return_value = [
        VirtualEntity("old", "Old"),
        VirtualEntity("ve-1", "Home"),
    ]

    async def resources(ve_id):
        if ve_id == "old":
            raise GlowApiError("gone", status=404)
        return _resources()

    mock_client.get_resources.side_effect = resources
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert state_of(hass, ELEC).state == "12.35"


async def test_malformed_response_costs_only_that_call(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """An oddly shaped response loses that value, not the whole update."""
    mock_client.get_tariff.side_effect = AttributeError("'str' has no 'get'")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert state_of(hass, ELEC).state == "12.35"
    assert state_of(hass, f"{ELEC}-rate").state == STATE_UNKNOWN


async def test_yesterday_fetched_in_full(
    hass: HomeAssistant, mock_client, config_entry, freezer
) -> None:
    """Shortly after midnight the whole of yesterday is requested."""
    freezer.move_to("2026-01-02 00:30:00-08:00")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    call = next(c for c in mock_client.get_readings.call_args_list if c.args[0] == ELEC)
    t_from, t_to = call.args[1], call.args[2]
    assert t_from.isoformat() == "2026-01-01T00:00:00-08:00"
    assert t_to.isoformat() == "2026-01-01T23:59:59-08:00"


async def test_action_entity_target(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """An entity target acts on that entity's meter only."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    mock_client.clear_cache.reset_mock()
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, GAS)
    await hass.services.async_call(
        DOMAIN, "clear_cache", {"entity_id": entity_id}, blocking=True
    )
    called = {call.args[0] for call in mock_client.clear_cache.call_args_list}
    assert called == {GAS, GAS_COST}


async def test_device_removal_needs_loaded_entry(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """Device removal is refused cleanly when the account isn't loaded."""
    from custom_components.hildebrandglow_dcc import async_remove_config_entry_device
    from homeassistant.helpers import device_registry as dr

    config_entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, "old")}
    )
    assert not await async_remove_config_entry_device(hass, config_entry, device)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert await async_remove_config_entry_device(hass, config_entry, device)
    meter = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, ELEC)})
    assert not await async_remove_config_entry_device(hass, config_entry, meter)


async def test_meter_points_once_per_window(
    hass: HomeAssistant, mock_client, config_entry, freezer
) -> None:
    """Meter point consent is fetched once per half-hourly window."""
    freezer.move_to("2026-01-02 11:59:00-08:00")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    mock_client.get_meter_points.reset_mock()
    for _ in range(6):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert mock_client.get_meter_points.call_count == 1
