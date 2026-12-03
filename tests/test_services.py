"""Tests for the catchup and clear_cache actions."""

from __future__ import annotations

import pytest

from custom_components.hildebrandglow_dcc.const import DOMAIN
from custom_components.hildebrandglow_dcc.glow_api import (
    GlowAuthError,
    GlowConnectionError,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import ELEC, ELEC_COST, ELEC_EXPORT, GAS


@pytest.fixture
async def loaded(hass: HomeAssistant, mock_client, config_entry):
    """Set up the integration and forget the calls made during setup."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    mock_client.catchup.reset_mock()
    mock_client.clear_cache.reset_mock()
    return config_entry


def _called(mock) -> set[str]:
    # A set, since the daily refresh that follows an action makes a catchup
    # call of its own for the same meter
    return {call.args[0] for call in mock.call_args_list}


def _device_id(hass: HomeAssistant, identifier: str) -> str:
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, identifier)})
    assert device is not None, identifier
    return device.id


async def test_entity_target(hass: HomeAssistant, mock_client, loaded) -> None:
    """Targeting one of a meter's entities acts on that meter only."""
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, ELEC)
    await hass.services.async_call(
        DOMAIN, "catchup", {"entity_id": entity_id}, blocking=True
    )
    assert _called(mock_client.catchup) == {ELEC}


async def test_device_target(hass: HomeAssistant, mock_client, loaded) -> None:
    """Targeting a meter's device acts on that meter only."""
    await hass.services.async_call(
        DOMAIN, "catchup", {"device_id": _device_id(hass, GAS)}, blocking=True
    )
    assert _called(mock_client.catchup) == {GAS}


async def test_clear_cache_covers_cost_and_export(
    hass: HomeAssistant, mock_client, loaded
) -> None:
    """Clearing a meter's cache also clears its cost and export resources."""
    await hass.services.async_call(
        DOMAIN, "clear_cache", {"device_id": _device_id(hass, ELEC)}, blocking=True
    )
    assert _called(mock_client.clear_cache) == {ELEC, ELEC_COST, ELEC_EXPORT}


async def test_device_without_meter(hass: HomeAssistant, mock_client, loaded) -> None:
    """A device with no meter behind it, such as a gateway, is rejected."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "catchup", {"device_id": _device_id(hass, "cad-1")}, blocking=True
        )
    assert err.value.translation_key == "no_meters"
    mock_client.catchup.assert_not_called()


async def test_unknown_device(hass: HomeAssistant, mock_client, loaded) -> None:
    """A device ID that doesn't exist is rejected."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "catchup", {"device_id": "no-such-device"}, blocking=True
        )
    assert err.value.translation_key == "unknown_device"
    mock_client.catchup.assert_not_called()


async def test_api_failure_reported(hass: HomeAssistant, mock_client, loaded) -> None:
    """A failing call is reported after every other meter has been tried."""

    async def catchup(resource_id):
        if resource_id == GAS:
            raise GlowConnectionError("down")
        return {}

    mock_client.catchup.side_effect = catchup
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "catchup", {}, blocking=True)
    assert err.value.translation_key == "action_failed"
    assert err.value.translation_placeholders["resources"] == GAS
    assert ELEC in _called(mock_client.catchup)


async def test_auth_failure_starts_reauth(
    hass: HomeAssistant, mock_client, loaded
) -> None:
    """A rejected token during an action starts re-authentication."""
    mock_client.catchup.side_effect = GlowAuthError("expired")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, "catchup", {}, blocking=True)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == SOURCE_REAUTH for flow in flows)


async def test_not_loaded(hass: HomeAssistant, mock_client, loaded) -> None:
    """The actions explain that nothing is loaded once the entry is unloaded."""
    assert await hass.config_entries.async_unload(loaded.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "catchup", {}, blocking=True)
    assert err.value.translation_key == "not_loaded"
