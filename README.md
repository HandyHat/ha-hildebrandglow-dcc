# Hildebrand Glow (DCC) Integration

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg?style=for-the-badge)](https://hacs.xyz/)
[![Validate](https://img.shields.io/github/actions/workflow/status/raymondjstone/ha-hildebrandglow-dcc/validate.yml?branch=main&style=for-the-badge&label=Validate)](https://github.com/raymondjstone/ha-hildebrandglow-dcc/actions/workflows/validate.yml)

Home Assistant integration for energy consumption data from UK SMETS (Smart) meters using the Hildebrand Glow API.

## Project status

This is a fork of the original [HandyHat/ha-hildebrandglow-dcc](https://github.com/HandyHat/ha-hildebrandglow-dcc) project. The original author has confirmed that they will not be coming back to the integration, and now use MQTT themselves, so this fork is the **maintained replacement** for it. It fixes the sensors that stopped updating, keeps up with Home Assistant's current standards, and adds an optional MQTT feed of its own (see [Real-time data over MQTT](#real-time-data-over-mqtt)).

If you are moving over from the original integration, the entities keep the same unique IDs, so existing entity IDs, dashboards and Energy dashboard history carry over.

This integration works without requiring a consumer device provided by Hildebrand Glow and can work with your existing smart meter. You'll need to set up your smart meter for free in the Bright app on [Android](https://play.google.com/store/apps/details?id=uk.co.hildebrand.brightionic&hl=en_GB) or [iOS](https://apps.apple.com/gb/app/bright/id1369989022). This will only work when using the Data Communications Company (DCC) backend, which all [SMETS 2 meters](https://www.smartme.co.uk/smets-2.html) and some [SMETS 1 meters](https://www.smartme.co.uk/smets-1.html) do. Once you can see your data in the app, you are good to go.

The DCC data is delayed by around 30 minutes. For real-time data, you can buy [Hildebrand Glow hardware](https://shop.glowmarkt.com/) (an IHD or Glow Stick). The integration detects the hardware through the API automatically, and can also take its live readings straight from the hardware's MQTT feed, so a separate MQTT integration is not needed.

Home Assistant 2025.8 or later is required.

## Installation

### Automated installation through HACS

You can install this component through [HACS](https://hacs.xyz/) to easily receive updates. Once HACS is installed, click this link:

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=raymondjstone&repository=ha-hildebrandglow-dcc&category=integration)

<details>
  <summary>Manually add to HACS</summary>
  In HACS, open the menu in the top right corner and choose <i>Custom repositories</i>. Add <code>https://github.com/raymondjstone/ha-hildebrandglow-dcc</code> with the type <i>Integration</i>, then search for <code>Hildebrand Glow (DCC)</code> and hit <i>Download</i>.
</details>

If you have the original HandyHat version installed, remove it from HACS first (keeping the integration's configuration), then add this repository. Both use the same domain, so your existing configuration is picked up.

### Manual installation

Copy the `custom_components/hildebrandglow_dcc/` directory and all of its files to your `config/custom_components/` directory.

## Configuration

Once installed, restart Home Assistant:

[![Open your Home Assistant instance and show the system dashboard.](https://my.home-assistant.io/badges/system_dashboard.svg)](https://my.home-assistant.io/redirect/system_dashboard/)

Then, add the integration:

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=hildebrandglow_dcc)


<details>
  <summary>Manually add the Integration</summary>
  Visit the <i>Integrations</i> section in Home Assistant and click the <i>Add</i> button in the bottom right corner. Search for <code>Hildebrand Glow (DCC)</code> and input your credentials. <b>You may need to clear your browser cache before the integration appears in the list.</b>
</details>

If your Bright password changes, choose <i>Reconfigure</i> on the integration to enter the new one. If the stored password stops working, Home Assistant also prompts you to re-authenticate.

## Sensors

Once you've authenticated, the integration will automatically set up the following sensors for each of the smart meters on your account:

- Usage (Today) - Consumption today (kWh)
- Cost (Today) - Total cost of today's consumption (GBP)
- Standing Charge - Current standing charge (GBP)
- Rate - Current tariff (GBP/kWh)
- Export (today) - Electricity exported today (kWh). Only created when the Glow API holds an `electricity.export` resource for the meter, e.g. for homes with solar panels.
- Last reading - Time of the newest reading the Glow platform holds for the meter, with the start of the available history and the resource details as attributes (diagnostic)
- Tariff - Name of the tariff currently applied to the meter, with the rate, standing charge and full tariff history as attributes (diagnostic; only created when the API holds tariff history for the meter)
- Meter point - One sensor per MPAN/MPRN on the account showing the meter point number, with the verification status, consent expiry date and the DCC inventory (meter manufacturer, model, firmware, serial/EUI, SMETS version) as attributes (diagnostic)

Where the API can report it, the meter's own identifying number is also recorded as the serial number on the meter's device in Home Assistant's device registry.

If your account has Glow hardware (an IHD/CAD), the integration detects this automatically at startup and creates these additional entities:

- Power (now) - Live electricity power draw in watts, polled once a minute (or pushed every few seconds with the [MQTT feed](#real-time-data-over-mqtt)). Marked unavailable if the hardware stops reporting for more than 10 minutes.
- Meter reading - The cumulative register reading as shown on the meter itself. On a dual-rate meter, such as Economy 7, this is the **combined** total of the day and night registers rather than either one on its own, so it will not match either figure shown individually on the meter's display. Meters report this in different units (Wh, kWh, or m³ for volume-based gas registers); whichever unit the API reports is used, and energy registers are displayed in kWh.
- Connectivity - A binary sensor per gateway device showing whether it is still sending data to the Glow platform, with the last-seen time as an attribute (diagnostic)

Accounts without Glow hardware simply don't get the hardware entities; the endpoints are probed once at startup and skipped silently if unsupported.

The usage and cost sensors will still show the previous day's data until shortly after 01:30 to ensure that all of the previous day's data is collected.

## Real-time data over MQTT

If you have a Glow IHD or Glow Stick, it can publish its readings over MQTT every few seconds. The integration can switch to that feed for its live data instead of polling the Glow API. It subscribes through Home Assistant's own [MQTT integration](https://www.home-assistant.io/integrations/mqtt/), which needs to be set up and connected to the broker the hardware publishes to.

1. Set the hardware to publish to your MQTT broker, e.g. the Mosquitto broker add-on, by entering the broker's address and credentials in the hardware's MQTT settings (see Hildebrand's instructions for your device). If you use Hildebrand's own broker instead (request access from support@glowmarkt.com), bridge it to your local broker.
2. Make sure the messages arrive: in **Settings → Devices & services → MQTT → Configure**, listen to `glow/#`. You should see messages on `glow/<device ID>/SENSOR/electricitymeter` and, for gas, `glow/<device ID>/SENSOR/gasmeter`.
3. In **Settings → Devices & services → Hildebrand Glow (DCC) → Configure**, turn on **Use the MQTT feed**. Change the topic prefix if your hardware publishes under something other than `glow`.

With the feed switched on:

- **From MQTT**: Usage (today), Rate, Standing charge, Power (now) and Meter reading. These keep the same entities, so their history carries on. The electricity meter also gets an Export meter reading sensor, which is disabled by default. For gas, the meter reading is the volume register in m³.
- **Still from the Glow API**: Cost (today), Export (today), Tariff, Last reading, the meter point sensors and the gateway connectivity sensor. Cost is the supplier's figure from the DCC, so during the day it lags behind the live usage figure by around 30 minutes.
- The hardware-only API endpoints are no longer polled.
- Messages are matched to meters by the MPAN/MPRN they carry. An account with one meter of each supply works even if the meter point can't be matched.
- The hardware sometimes publishes a zero or a dip in a register. These are ignored, as are falls in today's usage within the same day, so the Energy dashboard doesn't count the whole register again when the value recovers.
- Power (now) is marked unavailable if no electricity message arrives for 10 minutes. Gas meters only report every 30 minutes or so, so the gas sensors simply keep their last value between messages.

Turn the option off again to go back to polling the API.

If the data being shown is wrong, check the Bright app first. If it is also wrong there, you will need to contact your supplier and tell them to fix the data being provided to DCC Other Users, as Bright is one of these.

### Update frequency

Hildebrand's DCC backend only publishes new smart meter readings roughly twice an hour, so the DCC sensors are refreshed on the same cadence rather than continuously:

- Each meter's data is fetched by a single update every 5 minutes, but the DCC data (Usage, Cost, Export, Standing Charge, Rate and Tariff) is only requested when the clock is between :00-:05 or :30-:35 past the hour. Outside of those windows, the sensors keep their last known value. If that request fails, it is retried on the next update rather than waiting for the next window.
- The hardware-sourced entities are not tied to the half-hourly DCC cadence: Power (now) and Connectivity refresh every minute, while Meter reading and Last reading refresh every 5 minutes. With the [MQTT feed](#real-time-data-over-mqtt), the live sensors update whenever the hardware publishes.
- If one endpoint fails, the other sensors carry on and the failed one keeps its previous value. A meter's sensors are only marked unavailable when every request in an update fails.
- In practice this means you should expect each sensor's value (and its "last updated" time) to change shortly after each half hour, not every 5 minutes.
- The Glow API access token expires after 7 days. The integration renews it automatically ahead of expiry — by exchanging the current token for a fresh one where possible, falling back to your stored credentials — so no restart is needed to keep data flowing.
- If a sensor hasn't updated for longer than about 35 minutes, first check that the data is up to date in the Bright app, then try the `hildebrandglow_dcc.catchup` and `hildebrandglow_dcc.clear_cache` [services](#services), and finally enable [debug logging](#debugging) and look for errors from the integration.

## Services

Two actions are provided for when the data looks stale or wrong. Both accept a device target, or no target at all to cover every meter on the account, and both fetch the meter's data again straight afterwards:

- `hildebrandglow_dcc.catchup` - Asks the Glow platform to pull the latest available readings from the DCC. The integration already does this on its normal update cycle; the action is for forcing it by hand or from an automation.
- `hildebrandglow_dcc.clear_cache` - Drops the Glow platform's cached data for the meter, so the next request is answered from the underlying data.

## Energy Management

The sensors created integrate directly into Home Assistant's [Home Energy Management](https://www.home-assistant.io/docs/energy/).
It is recommended you use the daily usage and cost sensors in the Energy integration.

[![Open your Home Assistant instance and show your Energy configuration panel.](https://my.home-assistant.io/badges/config_energy.svg)](https://my.home-assistant.io/redirect/config_energy/)

## Debugging

When reporting an issue, please attach the integration's diagnostics (**Settings → Devices & services → Hildebrand Glow (DCC) → ⋮ → Download diagnostics**). Your credentials, meter point numbers, serial numbers and hardware IDs are removed from the file.

To debug the integration, add the following to your `configuration.yaml`

```yaml
logger:
  default: warning
  logs:
    custom_components.hildebrandglow_dcc: debug
```

## Development

To begin, it is recommended to create a virtual environment to install dependencies:

```bash
python -m venv dev-venv
. dev-venv\Scripts\activate
```

You can then install the dependencies that will allow you to develop:
`pip3 install -r requirements-dev.txt`

This will install `homeassistant`, `pytest-homeassistant-custom-component` and `ruff`. The integration itself has no external dependencies: it talks to the Glowmarkt API directly via `custom_components/hildebrandglow_dcc/glow_api.py`, and to the MQTT feed through Home Assistant's own MQTT integration.

### Code style and tests

The project uses [ruff](https://docs.astral.sh/ruff/) for linting and formatting, following Home Assistant's own settings, and pytest for the tests:

```bash
ruff check custom_components tests
ruff format custom_components tests
pytest
```

Home Assistant's test harness needs Linux or macOS. On Windows, run the tests in WSL; the GitHub workflow runs them on every push.

## Credits

Thanks go to:

- [HandyHat](https://github.com/HandyHat) and the [HandyHat/ha-hildebrandglow-dcc](https://github.com/HandyHat/ha-hildebrandglow-dcc) project, the original version from which this fork is derived.

- The [ha_hildebrand_glow_ihd_mqtt](https://github.com/megakid/ha_hildebrand_glow_ihd_mqtt) project, used for understanding the Glow MQTT message format.

- The [pyglowmarkt](https://github.com/cybermaggedon/pyglowmarkt) library, which was used to interact with the Hildebrand API before the integration switched to its own API client.

- The Hildebrand API [documentation](https://docs.glowmarkt.com/GlowmarktAPIDataRetrievalDocumentationIndividualUserForBright.pdf) and [Swagger UI](https://api.glowmarkt.com/api-docs/v0-1/resourcesys/).

- The [original project](https://github.com/unlobito/ha-hildebrandglow) from which HandyHat's project was forked.

- The [Hildebrand-Glow-Python-Library](https://github.com/ghostseven/Hildebrand-Glow-Python-Library), used for understanding the API.

- All of the contributors and users, without whom this integration wouldn't be where it is today.
