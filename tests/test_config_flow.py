"""Tests for the config and options flows."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hildebrandglow_dcc.const import DOMAIN
from custom_components.hildebrandglow_dcc.glow_api import (
    GlowAuthError,
    GlowConnectionError,
)
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


@pytest.fixture(autouse=True)
def mock_setup_entry():
    """Keep the flows from setting up the entries they create or reload."""
    with patch(
        "custom_components.hildebrandglow_dcc.async_setup_entry", return_value=True
    ):
        yield


USER_INPUT = {"username": "User@Example.com", "password": "secret"}


async def test_user_flow(hass: HomeAssistant, mock_client) -> None:
    """A user can add their account, recovering from an error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    mock_client.authenticate.side_effect = GlowAuthError("bad")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["errors"] == {"base": "invalid_auth"}

    mock_client.authenticate.side_effect = GlowConnectionError("down")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["errors"] == {"base": "cannot_connect"}

    mock_client.authenticate.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == USER_INPUT
    assert result["result"].unique_id == "user@example.com"


async def test_duplicate_account(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """The same account can't be added twice."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}, data=USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(hass: HomeAssistant, mock_client, config_entry) -> None:
    """Re-authentication stores the new password."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "new"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data["password"] == "new"


async def test_reconfigure(hass: HomeAssistant, mock_client, config_entry) -> None:
    """The password can be changed without removing the entry."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "changed"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data["password"] == "changed"


async def test_options_need_mqtt(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """The MQTT feed can't be switched on without the MQTT integration."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"mqtt_enabled": True, "mqtt_topic_prefix": "glow"}
    )
    assert result["errors"] == {"base": "mqtt_not_configured"}


async def test_options_enable_mqtt(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """With MQTT set up the feed can be switched on."""
    MockConfigEntry(domain="mqtt").add_to_hass(hass)
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"mqtt_enabled": True, "mqtt_topic_prefix": "glow/#"}
    )
    assert result["errors"] == {"mqtt_topic_prefix": "invalid_topic_prefix"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"mqtt_enabled": True, "mqtt_topic_prefix": " home/glow/ "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "mqtt_enabled": True,
        "mqtt_topic_prefix": "home/glow",
    }


async def test_options_disable_with_bad_prefix(
    hass: HomeAssistant, mock_client, config_entry
) -> None:
    """Switching the feed off isn't blocked by an unusable prefix."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"mqtt_enabled": False, "mqtt_topic_prefix": ""}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "mqtt_enabled": False,
        "mqtt_topic_prefix": "glow",
    }
