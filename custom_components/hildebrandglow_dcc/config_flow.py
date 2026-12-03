"""Config flow for the Hildebrand Glow (DCC) integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_MQTT_ENABLED,
    CONF_MQTT_TOPIC_PREFIX,
    DEFAULT_MQTT_TOPIC_PREFIX,
    DOMAIN,
)
from .glow_api import (
    GlowApiClient,
    GlowAuthError,
    GlowConnectionError,
    GlowTimeoutError,
)
from .models import GlowConfigEntry

_LOGGER = logging.getLogger(__name__)

TITLE = "Hildebrand Glow (DCC)"

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)

STEP_PASSWORD_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)


async def validate_input(hass: HomeAssistant, data: Mapping[str, Any]) -> None:
    """Check that the credentials authenticate with the Glow API."""
    client = GlowApiClient(
        async_get_clientsession(hass), data[CONF_USERNAME], data[CONF_PASSWORD]
    )
    await client.authenticate()


def _error_key(ex: Exception) -> str:
    """Map an exception raised by the API client onto a config flow error key."""
    if isinstance(ex, GlowTimeoutError):
        _LOGGER.debug("Timeout: %s", ex)
        return "timeout_connect"
    if isinstance(ex, GlowConnectionError):
        _LOGGER.debug("Cannot connect: %s", ex)
        return "cannot_connect"
    if isinstance(ex, GlowAuthError):
        _LOGGER.debug("Authentication failed: %s", ex)
        return "invalid_auth"
    _LOGGER.exception("Unexpected exception: %s", ex)
    return "unknown"


class GlowConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Hildebrand Glow (DCC)."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: GlowConfigEntry) -> GlowOptionsFlow:
        """Return the options flow, which switches the MQTT feed on and off."""
        return GlowOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the Bright account's credentials."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await validate_input(self.hass, user_input)
            except Exception as ex:  # noqa: BLE001  # pylint: disable=broad-except
                errors["base"] = _error_key(ex)
            else:
                # Only claim the unique ID once the credentials are known to
                # be valid, so an abandoned attempt can't block a retry
                await self.async_set_unique_id(user_input[CONF_USERNAME].lower())
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=TITLE, data=user_input)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle re-authentication when the stored credentials stop working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask the user for a new password."""
        return await self._async_step_password(
            "reauth_confirm", self._get_reauth_entry(), user_input
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user change the stored password."""
        return await self._async_step_password(
            "reconfigure", self._get_reconfigure_entry(), user_input
        )

    async def _async_step_password(
        self,
        step_id: str,
        entry: GlowConfigEntry,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Validate a new password for an existing entry and store it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            try:
                await validate_input(self.hass, data)
            except Exception as ex:  # noqa: BLE001  # pylint: disable=broad-except
                errors["base"] = _error_key(ex)
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )

        return self.async_show_form(
            step_id=step_id,
            data_schema=STEP_PASSWORD_DATA_SCHEMA,
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )


def _mqtt_configured(hass: HomeAssistant) -> bool:
    """Return whether Home Assistant's MQTT integration has been set up."""
    return bool(hass.config_entries.async_entries("mqtt"))


def _valid_prefix(prefix: str) -> bool:
    """Return whether a topic prefix can be used to build a topic filter."""
    return bool(prefix) and not any(char in prefix for char in "#+\0")


class GlowOptionsFlow(OptionsFlowWithReload):
    """Switch the real-time data between API polling and the MQTT feed."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the data source options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            enabled = user_input[CONF_MQTT_ENABLED]
            prefix = user_input[CONF_MQTT_TOPIC_PREFIX].strip().strip("/")
            if not enabled and not _valid_prefix(prefix):
                # Switching the feed off mustn't be blocked by the prefix
                prefix = DEFAULT_MQTT_TOPIC_PREFIX
            if enabled and not _mqtt_configured(self.hass):
                errors["base"] = "mqtt_not_configured"
            elif not _valid_prefix(prefix):
                errors[CONF_MQTT_TOPIC_PREFIX] = "invalid_topic_prefix"
            else:
                return self.async_create_entry(
                    data={
                        CONF_MQTT_ENABLED: enabled,
                        CONF_MQTT_TOPIC_PREFIX: prefix,
                    }
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_MQTT_ENABLED, default=False): bool,
                vol.Required(
                    CONF_MQTT_TOPIC_PREFIX, default=DEFAULT_MQTT_TOPIC_PREFIX
                ): str,
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or self.config_entry.options
            ),
            errors=errors,
        )
