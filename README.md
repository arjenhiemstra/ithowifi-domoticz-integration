# IthoWiFi - Domoticz plugin

Domoticz plugin for the [NRG.Watch add-on for Itho](https://github.com/arjenhiemstra/ithowifi): local control of Itho Daalderop ventilation units, heat pumps, Autotemp and DemandFlow/QualityFlow through the REST API of the add-on. No MQTT broker needed.

The plugin creates the same set of devices as the [Home Assistant integration](https://github.com/arjenhiemstra/ithowifi-ha-integration), in the form Domoticz offers: selector switches for the fan presets, sensors per status value, one selector per remote and sub devices for rooms, zones and kWh meters.

## Devices

All devices sit under one hardware entry. They carry a `DeviceID` that starts with `itho-` plus the last six hex characters of the add-on id, so two add-ons stay apart.

**Ventilation unit (CVE, HRU, DemandFlow, QualityFlow)**

- **Fan selector**: low, medium, high, auto, autonight, away, timer1, timer2, timer3 (cook30 and cook60 on a DemandFlow or QualityFlow). A DemandFlow gets low, high, the timers and the cook presets only; its remote has no medium or auto.
- **Fan speed** dimmer: the speed in percent, settable (not on a DemandFlow).
- **Timer duration** setpoint and **Start timer** push button: a timer with a free duration of 1 to 255 minutes (firmware 3.4.0 or newer).
- **Timer remaining**, **Last command**: what the add-on is doing.
- **Status sensors**: every value the unit reports (temperature, humidity, fan speed, CO2, bypass, counters, ...) as a Domoticz sensor of the matching type. Values with a unit the plugin does not know become a custom sensor with that unit as axis label; status words become text sensors. Diagnostic values (errors, counters) are created but not marked as used, so they stay out of the dashboard until you switch them on under Setup > Devices.

**Remotes**

- One **selector per remote** (virtual remotes and RF send remotes) with the presets that remote type supports. The selector shows the last preset sent through the add-on; a timer preset stays selected while the unit reports the timer running.
- **Remote sensors**: the values an RF remote reports (CO2, temperature, humidity, dew point, battery, motion, last command). An Itho Spider thermostat gets a writable **setpoint**, its temperature and its heat demand.

**Heat pump (WPU)**

- **Mode** (Heating, Hot water, Cooling, ...), **compressor** and **element** switches (read only), **fault** alert and **current fault** text (firmware 3.4.0 or newer).
- Optional experimental controls (parameter "Heat pump controls"): **outside temperature** setpoint sent to the unit, and **low tariff**, **block heating** and **block cooling** switches that use the unit's manual operation. The add-on needs the settings API enabled for the outside temperature.

**Autotemp**: one device set per room (temperature, setpoint, heating power) named after the room name given on the add-on, plus a room configuration warnings text (firmware 3.4.0 or newer).

**DemandFlow / QualityFlow**: status text and plenum CO2 on the add-on, and per zone CO2, valve position, airflow and humidity, named after the zone name given on the add-on (firmware 3.4.0-beta3 or newer).

**RF kWh meters** (Itho/Klimaatgarant, add-on with RF module, firmware 3.4.0 or newer): one kWh device per counter and a last reply text per meter.

**Itho settings**: every setting index you activate on the add-on (with the settings API on) becomes a setpoint device. A value you set is clamped to the range the unit reports and written through the add-on, which checks its own list.

**Add-on**: firmware text (installed and latest version) and a reboot push button.

## Requirements

- Domoticz 2023.1 or newer with the Python plugin system enabled (Python 3.8 or newer). Tested on Domoticz 2026.4 and 2025.2.
- NRG.Watch add-on firmware 3.0.0 or newer. Some devices need newer firmware, see above.
- The add-on reachable on your local network.

## Installation

1. Go to the Domoticz plugins folder (`plugins` next to the Domoticz binary, or `userdata/plugins` in the Docker image) and clone this repository:
   ```
   cd domoticz/plugins
   git clone https://github.com/arjenhiemstra/ithowifi-domoticz-integration ithowifi
   ```
2. Restart Domoticz.
3. Go to **Setup > Hardware**, pick type **IthoWiFi (NRG.Watch add-on for Itho)**, enter the IP address or hostname of the add-on and click **Add**.

Update with `git pull` in the plugin folder and a Domoticz restart.

## Parameters

| Parameter | Meaning |
|---|---|
| IP address, Port | Address of the add-on. Port 80 unless you changed it. |
| Username, Password | Only when API security is enabled on the add-on. |
| Status sensors | `All`, `Without diagnostics`, `Heat pump overview only` (the values of the add-on's heat pump landing page) or `None`. |
| Remote fans | `auto` (every configured remote on a DemandFlow, nothing elsewhere), `all`, `none` or a list like `vr:0,rf:1` (virtual remote 0 and RF remote 1). |
| Remote sensors | `all`, `none` or a list like `rf:0,rf:2`. |
| RF status source | Only for an add-on without a wired unit (RF standalone): the id (`50:05:C4`) or the name of the RF device whose status to show. |
| Heat pump controls | `On` adds the experimental outside temperature and manual operation switches. |

Changing a parameter restarts the plugin. Devices stay; a status value that disappears keeps its last reading. Domoticz keeps the name a device got when it was created (a room or zone renamed on the add-on later keeps its old name in Domoticz), rename devices in Domoticz as you like. Devices you do not want can be deleted in Domoticz; the plugin creates a device again only when the add-on reports the value.

## How it works

The plugin polls the add-on's REST API on a background thread: status and speed every 10 seconds, remotes every 30 seconds, device info every 5 minutes, and the heat pump faults, rooms, zones, kWh meters and settings on their own intervals. The requests run one at a time. Commands are sent at once when you operate a device in Domoticz.

## Troubleshooting

- **Nothing in the log**: a new hardware entry has its log level at 0. Set it to all (Setup > Hardware, edit the entry, log level) to see what the plugin reports, including errors.
- **Cannot connect**: check the address and that Domoticz can reach the add-on; with API security enabled on the add-on, fill in the username and password.
- **A sensor is missing**: the plugin creates a sensor when the add-on reports the value for the first time; some values exist only for specific unit types or firmware versions.

## Development

`tests/run_offline.py` runs the plugin against a real add-on without Domoticz, with a small stand-in for the `DomoticzEx` module:

```
python3 tests/run_offline.py 192.168.1.50 20 "itho-ABCDEF-vr0/1/Set Level/20"
```

## License

GPL-3.0, see [LICENSE](LICENSE).
