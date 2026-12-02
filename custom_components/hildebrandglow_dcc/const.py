"""Constants for the Hildebrand Glow (DCC) integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "hildebrandglow_dcc"
MANUFACTURER: Final = "Hildebrand"
MODEL: Final = "Glow (DCC)"

# Options
CONF_MQTT_ENABLED: Final = "mqtt_enabled"
CONF_MQTT_TOPIC_PREFIX: Final = "mqtt_topic_prefix"
# The prefix the Glow IHD and Glow Stick publish under by default
DEFAULT_MQTT_TOPIC_PREFIX: Final = "glow"

SERVICE_CATCHUP: Final = "catchup"
SERVICE_CLEAR_CACHE: Final = "clear_cache"

# Classifiers of the resources the integration builds sensors for
ELECTRICITY_USAGE: Final = "electricity.consumption"
GAS_USAGE: Final = "gas.consumption"
ELECTRICITY_COST: Final = "electricity.consumption.cost"
GAS_COST: Final = "gas.consumption.cost"
ELECTRICITY_EXPORT: Final = "electricity.export"
USAGE_CLASSIFIERS: Final = (ELECTRICITY_USAGE, GAS_USAGE)
COST_CLASSIFIERS: Final = (ELECTRICITY_COST, GAS_COST)

# The DCC data, tariffs and diagnostics are polled every 5 minutes, but the
# half-hourly DCC data is only requested in the windows where new data can
# have arrived (see should_update)
METER_SCAN_INTERVAL: Final = timedelta(minutes=5)
# The CAD pushes new instantaneous readings every few seconds, but polling a
# cloud API that fast would hammer it; once a minute is a fair compromise
POWER_SCAN_INTERVAL: Final = timedelta(seconds=60)
ACCOUNT_SCAN_INTERVAL: Final = timedelta(minutes=1)
# If the CAD stops reporting, /current keeps echoing its last value and the
# MQTT feed simply goes quiet. Mark the live sensors unavailable rather than
# showing a stale figure forever
LIVE_STALE_AFTER: Final = timedelta(minutes=10)
# The CAD normally reports every few seconds; treat a long silence as offline
GATEWAY_OFFLINE_AFTER: Final = timedelta(minutes=10)
