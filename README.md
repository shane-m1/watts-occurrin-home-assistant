# Watts Occurrin’ for Home Assistant

Shares the solar, grid and battery readings Home Assistant already has with your Watts Occurrin’ account, so friends can compare generation with you. It works with any inverter Home Assistant can read.

The app has the same steps with copyable values: at [watts-occurr.in](https://watts-occurr.in), **My system > Home Assistant > Show guide**. You need a Watts Occurrin’ account.

## Install

**From the Marketplace** (Home Assistant 2026.11 or later): **Settings > Marketplace > Add from link**, paste this address, then choose **Install**.

```text
https://github.com/shane-m1/watts-occurrin-home-assistant
```

Home Assistant asks you to connect a GitHub account, which it needs for any project added from a link. New versions then show up with your other Home Assistant updates.

**With HACS** (before 2026.11): HACS > three dots > **Custom repositories**, add the same address with type **Integration**, download **Watts Occurrin’**, then restart Home Assistant.

**By hand:** download the source code of the [latest release](https://github.com/shane-m1/watts-occurrin-home-assistant/releases/latest), copy `custom_components/watts_occurrin` into `custom_components` in your Home Assistant config folder, then restart Home Assistant.

Needs Home Assistant 2025.3 or later.

## Set up

1. Settings > Devices & services > **Add integration** > **Watts Occurrin’**.
2. In the Watts Occurrin’ app, open **My system > Home Assistant** and choose **Get a connection code**. Type it into Home Assistant within 10 minutes. There's no password: the code gives Home Assistant an upload-only session for one year, and works once.
3. Choose your sensors. They're filled in from your Energy dashboard, then from your inverter's own sensors if we know its integration (see below). Just after a restart it waits up to two minutes for sensors to come back. If it finds nothing you can look again, or choose them yourself: type **pv**, **solar** or your inverter's make in the first box to find yours:
   - **Solar power** (required).
   - **Grid**: one signed power sensor (positive when importing, which is Home Assistant's convention; tick the box if yours is positive when exporting), or separate import and export sensors, under **My grid or battery has two sensors**.
   - **Battery**: one signed power sensor (positive when discharging; tick the box if yours is positive when charging), or separate charge and discharge sensors, plus the charge level in %.
   - **Home consumption** (optional). Left empty, it's worked out as solar + import − export + discharge − charge.
   - **Panel strings** (optional): your inverter's power sensor for each string, PV1 to PV8, so the app can compare your roof faces.

4. Check the readings. The next page shows what your sensors say right now, such as "importing 0.40 kW", and today's kWh so far, before anything is saved.

**Inverters it recognises**: Fox ESS (foxess, foxess_modbus, Predbat), GivEnergy (GivTCP, givenergy_local), SolaX and others through solax_modbus, Huawei, Sigenergy, Sungrow (mkaiser), Enphase, SolarEdge (cloud, and solaredge_modbus_multi without a battery), Tesla Powerwall (local, Tesla Fleet, Teslemetry, Tessie), GoodWe, Fronius, Growatt hybrids, SMA, Sunsynk, and Deye and others through Solarman. For Sunsynk and Solarman you choose the grid and battery power sensors yourself, because those integrations don't say which way round they are. For any other make it looks for a single solar power sensor by name. With two inverters, you choose.

Power sensors in W, kW or MW work best. Energy counters in Wh, kWh or MWh also work: the integration turns them into average power over the last five minutes, and starts again when a counter resets. Readings that are unavailable are left out rather than sent as 0.

**Panel strings** are optional: leave them empty and everything else works the same. They're filled in where the integration has a power sensor for each string, such as Fox ESS (foxess, foxess_modbus, Predbat), solax_modbus, GoodWe, Growatt and Solarman. Where there isn't one, there's nothing to choose. If you set up before 1.0.4, open **Configure** to add them.

**Daily totals in kWh** give each day's totals, so they match your inverter's own app instead of being worked out from power readings. They come from your Energy dashboard: all its solar, grid tariffs and batteries added up. You don't need to choose anything if the dashboard is set up. To use others, pick them in the kWh fields, and choose totals that keep going up rather than ones named "today" (one that Home Assistant would miscount is refused). Home use is worked out from the rest unless you pick a sensor for it.

**System details** (optional) fill in **My system** in the app: export limit, battery size and power, and the inverter's make, model and rating. They're filled in for the inverters that show them in Home Assistant, such as Fox ESS through Predbat, Sigenergy, Huawei and SolaX. Some integrations hide them until you enable them on the device's page. What you share here takes the place of what you typed in the app, and your approved friends can see it. If you're on Top of the Watts, the export limit and battery size are public. An export limit set as high as it goes is taken as no limit.

To change sensors later: Settings > Devices & services > Watts Occurrin’ > **Configure**.

## How it uploads

- Every sensor is read once a minute, on the minute. Each finished five minutes is sent as an average (the battery's level as it ended), and the newest reading as it is.
- Today's kWh so far goes with every batch, from Home Assistant's own statistics plus what the sensor has counted since. The past 30 days go once when you install or update, then once a day after 00:15.
- When you first connect, or when Watts Occurrin’ asks, the five-minute readings Home Assistant still holds (usually about 10 days, including from before you connected) are sent too, a part with each upload, so your graphs start full.
- The system details go after each start and then once a day.
- The first batch goes as soon as you finish setting up. The next goes at the first five-minute boundary at least five minutes later (so up to nine minutes), with every reading in between.
- After that, one batch is sent every five minutes, 10 seconds after each five-minute boundary (12:00:10, 12:05:10, …). The Watts Occurrin’ API accepts one push per account every five minutes, and the integration never sends two pushes that the API might have stored less than five minutes apart. That holds across restarts, because the time of each push is saved before it is sent.
- If the API answers 429, nothing was stored. The integration keeps the readings and waits for the time the API gives (`nextPushAt` or `Retry-After`). If that's within a minute, it pushes then; otherwise at the next five-minute slot.
- If Home Assistant or the internet is down, or the API has a problem, readings stay queued (in `.storage/watts_occurrin.<entry id>`, kept across restarts, up to 30 days) and go out oldest first, up to 500 readings per push, one push every five minutes. The API keeps one value per reading for each five-minute slot, so the integration sends just those: a day's backlog clears in about four pushes, 20 minutes.
- If the connection is signed out (for example after **Sign out** or after a year), uploads stop, readings keep queuing, and Home Assistant asks for a new connection code.

Four diagnostic sensors show how it's going: **Upload status**, **Last upload**, **Next upload** and **Minutes waiting to upload**.

## Security

- No password is ever entered or stored. The connection code is single use and expires after 10 minutes.
- The session token is stored in Home Assistant's config entry storage (`.storage/core.config_entries`), like every other integration's credentials. It can upload readings and update your profile, and can't read anyone's data.
- Deleting the integration signs the session out. You can also disconnect from **My system** in the app.
- Found a weakness? Please email security@watts-occurr.in rather than opening an issue.

## Update

Installed from the Marketplace or HACS: install the update when Home Assistant offers it, then restart. Installed by hand: copy the new folder over the old one and restart. Your settings and queued readings are kept.

## Development

```sh
pip install -r tests/requirements.txt
pytest            # runs the integration on a real Home Assistant core, against a fake API with the real rules
ruff check . && ruff format --check .
```

The API it uploads to is described in the [Connector API reference](https://watts-occurr.in/docs/connector-api.md).

## Licence

Copyright 2026 the Watts Occurrin’ authors. Licensed under the [Apache License 2.0](LICENSE).
