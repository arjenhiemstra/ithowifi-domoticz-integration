# IthoWiFi Domoticz plugin: local control of Itho Daalderop units through the NRG.Watch add-on REST API.
#
# Author: Arjen Hiemstra
"""
<plugin key="IthoWiFi" name="IthoWiFi (NRG.Watch add-on for Itho)" author="Arjen Hiemstra" version="0.1.0" externallink="https://github.com/arjenhiemstra/ithowifi-domoticz-integration">
    <description>
        <h2>IthoWiFi</h2><br/>
        Local control of an Itho Daalderop ventilation unit, heat pump, Autotemp or DemandFlow through the
        REST API of the NRG.Watch add-on (firmware 3.0.0 or newer, no MQTT needed).<br/><br/>
        <h3>Devices</h3>
        <ul style="list-style-type:square">
            <li>Fan selector (low, medium, high, auto, autonight, away, timers) and a fan speed dimmer</li>
            <li>Status sensors of the unit (temperature, humidity, fan speed, CO2, counters, ...)</li>
            <li>One selector per remote (virtual or RF) and the values a remote reports (CO2, temperature, humidity, battery)</li>
            <li>Heat pump: mode, compressor, element, faults; optional outside temperature and manual operation switches</li>
            <li>Autotemp rooms, DemandFlow zones and RF kWh meters as their own devices</li>
            <li>Activated Itho settings as setpoints, timer with a free duration, reboot</li>
        </ul>
        <h3>Configuration</h3>
        Remote fans: <b>auto</b> (all remotes on a DemandFlow, none elsewhere), <b>all</b>, <b>none</b> or a list like <b>vr:0,rf:1</b>.<br/>
        Remote sensors: <b>all</b>, <b>none</b> or a list like <b>rf:0,rf:2</b>.<br/>
        RF status source: only for an add-on without a wired unit (RF standalone): the id (50:05:C4) or name of the RF device whose status to show.
    </description>
    <params>
        <param field="Address" label="IP address or hostname" width="200px" required="true" default=""/>
        <param field="Port" label="Port" width="60px" required="true" default="80"/>
        <param field="Username" label="Username (API security)" width="200px" default=""/>
        <param field="Password" label="Password" width="200px" default="" password="true"/>
        <param field="Mode1" label="Status sensors" width="220px">
            <options>
                <option label="All" value="all" default="true"/>
                <option label="Without diagnostics" value="nodiag"/>
                <option label="Heat pump overview only" value="overview"/>
                <option label="None" value="none"/>
            </options>
        </param>
        <param field="Mode2" label="Remote fans" width="200px" default="auto"/>
        <param field="Mode3" label="Remote sensors" width="200px" default="all"/>
        <param field="Mode4" label="RF status source (standalone)" width="200px" default=""/>
        <param field="Mode5" label="Heat pump controls (experimental)" width="100px">
            <options>
                <option label="Off" value="off" default="true"/>
                <option label="On" value="on"/>
            </options>
        </param>
        <param field="Mode6" label="Debug" width="150px">
            <options>
                <option label="None" value="0" default="true"/>
                <option label="Python Only" value="2"/>
                <option label="Basic Debugging" value="62"/>
                <option label="All" value="-1"/>
            </options>
        </param>
    </params>
</plugin>
"""
import json
import math
import os
import queue
import sys
import time
from datetime import datetime

import DomoticzEx as Domoticz

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ithoapi  # noqa: E402
from ithoapi import (  # noqa: E402
    ApiConnectionError, ApiError, ApiNotFoundError, IthoApi, Poller, classify, is_autotemp_device,
    is_cook_device, is_demandflow_device, is_diagnostic, is_empty_slot, is_fan_device, is_heatpump_device,
    joined_rf_source_ids, main_fan_rf_index, num, parse_selection, parse_sensor_selection, remaining_timer_minutes,
    remote_presets, split_label,
)

# poll intervals in seconds
INTERVAL_STATUS = 10
INTERVAL_REMOTES = 30
INTERVAL_DEVICEINFO = 300
INTERVAL_KWHMETERS = 30
INTERVAL_WPU_FAULTS = 30
INTERVAL_ROOMS = 300
INTERVAL_ROOMS_READING = 15
INTERVAL_ZONES = 30
INTERVAL_SETTINGS = 300
INTERVAL_RFSTATUS = 10

# units on the add-on's own device
U_FAN = 1
U_FAN_SPEED = 2
U_LASTCMD = 3
U_TIMER_REMAINING = 4
U_TIMER_DURATION = 5
U_START_TIMER = 6
U_REBOOT = 7
U_FIRMWARE = 8
U_WPU_MODE = 9
U_WPU_COMPRESSOR = 10
U_WPU_ELEMENT = 11
U_WPU_FAULT = 12
U_WPU_FAULT_TEXT = 13
U_WPU_OUTSIDE = 14
U_WPU_LOWTARIFF = 15
U_WPU_BLOCK_HEAT = 16
U_WPU_BLOCK_COOL = 17
U_DF_STATUS = 18
U_DF_PLENUM_CO2 = 19
U_AT_WARNINGS = 20
STATUS_UNIT_FIRST, STATUS_UNIT_LAST = 30, 199
SETTING_UNIT_FIRST, SETTING_UNIT_LAST = 200, 254

# units on a remote's device
U_REMOTE_FAN = 1
REMOTE_CAP_UNITS = {
    "co2": (11, "CO2", "Air Quality", ""),
    "temp": (12, "Temperature", "Temperature", ""),
    "hum": (13, "Humidity", "Humidity", ""),
    "dewpoint": (14, "Dew point", "Temperature", ""),
    "setpoint": (15, "Setpoint", "Set Point", ""),
    "battery": (16, "Battery", "Percentage", ""),
    "pir": (17, "Motion", "Switch", ""),
    "lastcmdmsg": (18, "Last command", "Text", ""),
    "demand": (19, "Heat demand", "Percentage", ""),
}
# values an RF remote type reports (same table as the add-on's discovery)
REMOTE_TYPE_CAPS = {0x1298: ("temp", "co2"), 0x12A0: ("temp", "hum", "dewpoint", "battery"), 0x2E10: ("pir",)}

ROOM_UNITS = (("Room {n} temp", 1, "Temperature", "Temperature"),
              ("Room {n} setp", 2, "Setpoint", "Temperature"),
              ("Room {n} power % (%)", 3, "Heating power", "Percentage"))
ZONE_UNITS = (("co2", 1, "CO2", "Air Quality"), ("valve", 2, "Valve position", "Percentage"),
              ("flow", 3, "Airflow", "Custom", "m3/h"), ("rh", 4, "Humidity", "Humidity"))

# heat pump manual operation (4030): index, (value, checked) for on and for off
WPU_SWITCHES = {
    U_WPU_LOWTARIFF: ("Low tariff", 15, (1, 1), (0, 0)),
    U_WPU_BLOCK_HEAT: ("Block heating", 30, (0, 1), (0, 0)),
    U_WPU_BLOCK_COOL: ("Block cooling", 34, (0, 1), (1, 0)),
}

MAX_FAILED_POLLS = 3


def _opt(**kwargs):
    return {k: str(v) for k, v in kwargs.items() if v is not None}


def _selector_options(levels):
    return {
        "LevelActions": "|" * len(levels),
        "LevelNames": "Off|" + "|".join(levels),
        "LevelOffHidden": "true",
        "SelectorStyle": "0" if len(levels) <= 6 else "1",
    }


def _humidity_comfort(h):
    if h < 40:
        return "2"
    if h > 70:
        return "3"
    return "1"


class IthoPlugin:
    def __init__(self):
        self.api = None
        self.poller = None
        self.results = queue.Queue()
        self.prefix = "itho"
        self.devtype = ""
        self.info = {}
        self.status = {}
        self.speed = {}
        self.remotes = []
        self.vremotes = []
        self.settings = {}
        self.rooms = {}
        self.use_rf = False
        self.rf_standalone = False
        self.rf_source = ""
        self.sensor_mode = "all"
        self.wpu_controls = False
        self.failed_status_polls = 0
        self.rooms_refresh_requested = False
        self.rf_polling = False
        self.vremotes_available = True
        self.last_remote_preset = {}
        self.unsupported = set()
        # dynamic units per device: {devid: {key: {"unit": n, "type": typename}}}, kept in a file next to
        # the plugin because Domoticz rewrites the Options of custom sensors
        self.unit_map = {}
        self.unit_map_file = None

    # ---- Domoticz glue ----

    def onStart(self):
        if Parameters["Mode6"] != "0":
            Domoticz.Debugging(int(Parameters["Mode6"]))
        self.sensor_mode = Parameters["Mode1"] or "all"
        self.rf_source = (Parameters["Mode4"] or "").strip()
        self.wpu_controls = Parameters["Mode5"] == "on"
        self.api = IthoApi(Parameters["Address"], Parameters["Port"] or 80, Parameters["Username"], Parameters["Password"])
        Domoticz.Heartbeat(5)
        home = Parameters.get("HomeFolder") or os.path.dirname(os.path.abspath(__file__))
        self.unit_map_file = os.path.join(home, "units_%s.json" % str(Parameters.get("HardwareID", "0")))
        self._load_unit_map()

        try:
            self.info = self.api.get_deviceinfo()
        except ApiError as err:
            Domoticz.Error("Add-on %s not reachable at start: %s. Retrying in the background." % (Parameters["Address"], err))
            self.info = {}
        self._apply_deviceinfo(self.info)

        self.poller = Poller(self.results)
        self.poller.add("deviceinfo", INTERVAL_DEVICEINFO, self.api.get_deviceinfo, first_delay=INTERVAL_DEVICEINFO if self.info else 5)
        self.poller.add("status", INTERVAL_STATUS, self._fetch_status)
        self.poller.add("remotes", INTERVAL_REMOTES, self._fetch_remotes)
        self.poller.add("kwhmeters", INTERVAL_KWHMETERS, self.api.get_kwhmeters, first_delay=3)
        self.poller.add("settings", INTERVAL_SETTINGS, self._fetch_settings, first_delay=6)
        self.poller.add("rfstatus", INTERVAL_RFSTATUS, self.api.get_rfstatus)
        self.poller.disable("rfstatus")
        if is_heatpump_device(self.devtype):
            self.poller.add("wpufaults", INTERVAL_WPU_FAULTS, self.api.get_wpu_faults, first_delay=2)
        if is_autotemp_device(self.devtype):
            self.poller.add("rooms", INTERVAL_ROOMS, self.api.get_autotemp_rooms, first_delay=2)
        if is_demandflow_device(self.devtype):
            self.poller.add("zones", INTERVAL_ZONES, self.api.get_demandflow_zones, first_delay=2)
        self.poller.start()
        Domoticz.Log("IthoWiFi plugin started for %s (%s, firmware %s)" % (
            Parameters["Address"], self.devtype or "unknown device", self.info.get("add-on_fwversion", "?")))

    def onStop(self):
        if self.poller:
            self.poller.stop()
        Domoticz.Log("IthoWiFi plugin stopped")

    def onHeartbeat(self):
        handled = 0
        while handled < 50:
            try:
                name, data, err = self.results.get_nowait()
            except queue.Empty:
                break
            handled += 1
            try:
                self._handle_result(name, data, err)
            except Exception as exc:  # noqa: BLE001
                Domoticz.Error("Handling %s failed: %s" % (name, exc))

    def onCommand(self, DeviceID, Unit, Command, Level, Color):
        Domoticz.Debug("onCommand %s/%s %s level %s" % (DeviceID, Unit, Command, Level))
        try:
            self._command(DeviceID, int(Unit), str(Command), Level)
        except ApiError as err:
            Domoticz.Error("Command on %s/%s failed: %s" % (DeviceID, Unit, err))
        except Exception as exc:  # noqa: BLE001
            Domoticz.Error("Command on %s/%s failed: %s" % (DeviceID, Unit, exc))

    # ---- fetch functions run on the poller thread (no Domoticz calls) ----

    def _fetch_status(self):
        speed = self.api.get_speed()
        lastcmd = self.api.get_lastcmd()
        if self.rf_standalone and self.rf_source:
            if ":" in self.rf_source or (len(self.rf_source) == 6 and all(c in "0123456789abcdefABCDEF" for c in self.rf_source)):
                sid = self.rf_source.upper().replace(":", "")
                sid = ":".join(sid[i:i + 2] for i in range(0, 6, 2))
                status = self.api.get_rfstatus(source_id=sid)
            else:
                status = self.api.get_rfstatus(name=self.rf_source)
        else:
            status = self.api.get_status()
        return {"speed": speed, "lastcmd": lastcmd, "status": status}

    def _fetch_remotes(self):
        rf = []
        try:
            rf = self.api.get_remotes()
        except ApiNotFoundError:
            rf = []
        vr = []
        if self.vremotes_available:
            try:
                vr = self.api.get_vremotes()
            except ApiNotFoundError:
                self.vremotes_available = False
            except ApiError as err:
                if isinstance(err, ApiConnectionError):
                    raise
        return {"rf": rf, "vr": vr}

    def _fetch_settings(self):
        listing = self.api.get_settings_activated()
        out = {}
        for item in listing.get("activated") or []:
            index = item.get("index")
            if index is None:
                continue
            index = int(index)
            try:
                out[index] = self.api.get_setting(index)
            except ApiError as err:
                if isinstance(err, ApiConnectionError):
                    raise
                out[index] = {"index": index, "label": item.get("label")}
        return {"settings_api": int(listing.get("settings_api", 0) or 0), "settings": out}

    # ---- results on the plugin thread ----

    def _handle_result(self, name, data, err):
        if err is not None:
            if isinstance(err, ApiNotFoundError) or (name == "settings" and "index" in str(err)):
                if name not in self.unsupported:
                    self.unsupported.add(name)
                    Domoticz.Debug("%s not supported by this firmware, polling stopped" % name)
                self.poller.disable(name)
                return
            if name == "status":
                self.failed_status_polls += 1
                if self.failed_status_polls == MAX_FAILED_POLLS:
                    Domoticz.Error("Add-on %s: %s" % (Parameters["Address"], err))
            elif isinstance(err, ApiConnectionError):
                Domoticz.Debug("%s: %s" % (name, err))
            else:
                Domoticz.Debug("%s failed: %s" % (name, err))
            return
        if name == "status":
            self.failed_status_polls = 0
            self._on_status(data)
        elif name == "deviceinfo":
            self._apply_deviceinfo(data)
            self._update_firmware_text()
        elif name == "remotes":
            self._on_remotes(data)
        elif name == "kwhmeters":
            self._on_kwhmeters(data)
        elif name == "wpufaults":
            self._on_wpu_faults(data)
        elif name == "rooms":
            self._on_rooms(data)
        elif name == "zones":
            self._on_zones(data)
        elif name == "settings":
            self._on_settings(data)
        elif name == "rfstatus":
            self._on_rfstatus(data)

    def _apply_deviceinfo(self, info):
        if not info:
            return
        self.info = info
        new_devtype = info.get("itho_devtype") or ""
        hwid = (info.get("add-on_hwid") or "itho").replace(":", "")
        self.prefix = "itho-" + hwid[-6:].upper()
        if new_devtype != self.devtype:
            self.devtype = new_devtype
            self.rf_standalone = info.get("itho_rf_standalone", 0) == 1 or new_devtype in ithoapi.UNKNOWN_DEVTYPES
            self.use_rf = self.rf_standalone or info.get("itho_control_interface", 0) == 1
            self._create_fixed_units()
            if self.poller:
                if is_heatpump_device(self.devtype):
                    self.poller.add("wpufaults", INTERVAL_WPU_FAULTS, self.api.get_wpu_faults)
                if is_autotemp_device(self.devtype):
                    self.poller.add("rooms", INTERVAL_ROOMS, self.api.get_autotemp_rooms)
                if is_demandflow_device(self.devtype):
                    self.poller.add("zones", INTERVAL_ZONES, self.api.get_demandflow_zones)

    # ---- unit helpers ----

    def _dev(self, devid):
        return Devices.get(devid) if hasattr(Devices, "get") else (Devices[devid] if devid in Devices else None)

    def _unit(self, devid, unit):
        dev = self._dev(devid)
        if dev is None:
            return None
        return dev.Units.get(unit) if hasattr(dev.Units, "get") else (dev.Units[unit] if unit in dev.Units else None)

    def _ensure(self, devid, unit, name, typename, options=None, used=1, description=""):
        """Create the unit when missing; returns it."""
        u = self._unit(devid, unit)
        if u is not None:
            return u
        kwargs = {"Name": name, "DeviceID": devid, "Unit": unit, "TypeName": typename, "Used": used}
        if options:
            kwargs["Options"] = options
        if description:
            kwargs["Description"] = description
        Domoticz.Unit(**kwargs).Create()
        Domoticz.Debug("Created %s/%d %s (%s)" % (devid, unit, name, typename))
        return self._unit(devid, unit)

    def _set(self, devid, unit, nvalue, svalue, name=None, options=None, force=False):
        u = self._unit(devid, unit)
        if u is None:
            return
        svalue = "" if svalue is None else str(svalue)
        changed = force or u.nValue != nvalue or u.sValue != svalue
        if name and u.Name != name:
            u.Name = name
            changed = True
        if options and dict(u.Options or {}) != options:
            u.Options = options
            changed = True
        if changed:
            u.nValue = nvalue
            u.sValue = svalue
            u.Update(Log=False)

    def _set_typed(self, devid, unit, typename, value):
        """Write a value to a unit by Domoticz type."""
        if value is None or value == "not available":
            return
        if typename == "Temperature":
            v = num(value)
            if v is not None:
                self._set(devid, unit, 0, "%.1f" % v)
        elif typename == "Humidity":
            v = num(value)
            if v is not None:
                self._set(devid, unit, int(round(v)), _humidity_comfort(v))
        elif typename == "Percentage":
            v = num(value)
            if v is not None:
                self._set(devid, unit, 0, "%.1f" % v)
        elif typename == "Air Quality":
            v = num(value)
            if v is not None:
                self._set(devid, unit, int(round(v)), "")
        elif typename in ("kWh", "Wh", "MWh"):
            v = num(value)
            if v is not None:
                factor = {"kWh": 1000.0, "Wh": 1.0, "MWh": 1000000.0}[typename]
                self._set(devid, unit, 0, "0;%.0f" % (v * factor))
        elif typename == "Pressure":
            v = num(value)
            if v is not None:
                self._set(devid, unit, 0, "%.2f" % v)
        elif typename == "Set Point":
            v = num(value)
            if v is not None:
                self._set(devid, unit, 0, "%.1f" % v)
        elif typename == "Switch":
            on = value in (True, 1, "1", "on", "On", "yes", "Yes", "true") or (num(value) or 0) > 0
            self._set(devid, unit, 1 if on else 0, "On" if on else "Off")
        elif typename == "Custom":
            v = num(value)
            self._set(devid, unit, 0, ("%g" % v) if v is not None else str(value))
        else:
            self._set(devid, unit, 0, str(value))

    def _set_selector(self, devid, unit, levels, preset):
        if preset not in levels:
            return
        level = 10 * (levels.index(preset) + 1)
        self._set(devid, unit, 1, str(level))

    def _selector_preset(self, devid, unit, level):
        u = self._unit(devid, unit)
        if u is None:
            return None
        names = (u.Options or {}).get("LevelNames", "").split("|")
        i = int(level) // 10
        return names[i] if 0 < i < len(names) else None

    def _free_unit(self, devid, first, last):
        dev = self._dev(devid)
        taken = set()
        if dev is not None:
            for k in dev.Units:
                try:
                    taken.add(int(k))
                except (TypeError, ValueError):
                    pass
        for u in range(first, last + 1):
            if u not in taken:
                return u
        Domoticz.Debug("No free unit on %s: %d units in use" % (devid, len(taken)))
        return None

    def _load_unit_map(self):
        try:
            with open(self.unit_map_file) as f:
                self.unit_map = json.load(f)
        except (OSError, ValueError):
            self.unit_map = {}

    def _save_unit_map(self):
        try:
            with open(self.unit_map_file, "w") as f:
                json.dump(self.unit_map, f, indent=1, sort_keys=True)
        except OSError as err:
            Domoticz.Error("Cannot write %s: %s" % (self.unit_map_file, err))

    def _overflow_devids(self, devid):
        """Extra DeviceIDs that take status sensors when the first one is full (255 units each)."""
        return [devid + "-" + c for c in "bcd"]

    def _dynamic_units(self, devid, option_key, first, last, overflow=False):
        """Dynamic units of a device: key -> {"dev", "unit", "type"}, from the map file, completed from the unit options."""
        out = {}
        for key, v in (self.unit_map.get(devid) or {}).items():
            out[key] = {"dev": v.get("dev", devid), "unit": int(v["unit"]), "type": v.get("type", "Text")}
        scan = [(devid, first, last)]
        if overflow:
            scan += [(d, 1, 254) for d in self._overflow_devids(devid)]
        for dev_id, lo, hi in scan:
            dev = self._dev(dev_id)
            if dev is None:
                continue
            for unit, u in dev.Units.items():
                unit = int(unit)
                if lo <= unit <= hi:
                    opts = dict(u.Options or {})
                    key = opts.get(option_key)
                    if key and key not in out:
                        out[key] = {"dev": dev_id, "unit": unit, "type": opts.get("itho_type", "Text")}
        # drop entries whose unit the user deleted in Domoticz
        return {k: v for k, v in out.items() if self._unit(v["dev"], v["unit"]) is not None}

    def _alloc_unit(self, devid, first, last, overflow=False):
        """(DeviceID, unit) for a new dynamic unit, spilling over to the extra DeviceIDs when full."""
        unit = self._free_unit(devid, first, last)
        if unit is not None:
            return devid, unit
        if overflow:
            for dev_id in self._overflow_devids(devid):
                unit = self._free_unit(dev_id, 1, 254)
                if unit is not None:
                    return dev_id, unit
        return None, None

    def _remember_unit(self, devid, key, dev_id, unit, typename):
        self.unit_map.setdefault(devid, {})[key] = {"dev": dev_id, "unit": unit, "type": typename}
        self._save_unit_map()

    # ---- fixed units of the add-on's device ----

    def _main_fan_levels(self):
        if is_demandflow_device(self.devtype):
            return ["low", "high", "timer1", "timer2", "timer3", "cook30", "cook60"]
        levels = ["low", "medium", "high", "auto", "autonight", "away", "timer1", "timer2", "timer3"]
        if is_cook_device(self.devtype):
            levels += ["cook30", "cook60"]
        return levels

    def _create_fixed_units(self):
        d = self.prefix
        name = "Itho " + (self.devtype or "add-on")
        self._ensure(d, U_FIRMWARE, "Itho add-on firmware", "Text", used=0)
        self._ensure(d, U_REBOOT, "Itho add-on reboot", "Push On", used=0)
        if is_fan_device(self.devtype):
            levels = self._main_fan_levels()
            self._ensure(d, U_FAN, name, "Selector Switch", options=_selector_options(levels))
            u = self._unit(d, U_FAN)
            if u is not None and ((u.Options or {}).get("LevelNames") != _selector_options(levels)["LevelNames"] or u.Name != name):
                # the device type changed: new presets and name, state back to off
                u.Options = _selector_options(levels)
                u.Name = name
                u.nValue, u.sValue = 0, "0"
                u.Update(Log=False)
            if not is_demandflow_device(self.devtype):
                self._ensure(d, U_FAN_SPEED, "Itho fan speed", "Dimmer")
                self._ensure(d, U_TIMER_DURATION, "Itho timer duration (min)", "Set Point", used=0,
                             description="Minutes for the Start timer button (1 to 255)")
                self._ensure(d, U_START_TIMER, "Itho start timer", "Push On", used=0)
                self._ensure(d, U_TIMER_REMAINING, "Itho timer remaining", "Custom", options={"Custom": "1;min"}, used=0)
                u = self._unit(d, U_TIMER_DURATION)
                if u is not None and not u.sValue:
                    self._set(d, U_TIMER_DURATION, 0, "30.0")
            self._ensure(d, U_LASTCMD, "Itho last command", "Text", used=0)
        if is_heatpump_device(self.devtype):
            self._ensure(d, U_WPU_MODE, "Heat pump mode", "Text")
            self._ensure(d, U_WPU_COMPRESSOR, "Heat pump compressor", "Switch", description="Read only")
            self._ensure(d, U_WPU_ELEMENT, "Heat pump element", "Switch", description="Read only")
            if self.wpu_controls:
                self._ensure(d, U_WPU_OUTSIDE, "Heat pump outside temperature", "Set Point",
                             description="Outside temperature sent to the heat pump (experimental)")
                for unit, (label, _i, _on, _off) in WPU_SWITCHES.items():
                    self._ensure(d, unit, "Heat pump " + label.lower(), "Switch", description="Manual operation (experimental)")
        if is_demandflow_device(self.devtype):
            self._ensure(d, U_DF_STATUS, "DemandFlow status", "Text")
            self._ensure(d, U_DF_PLENUM_CO2, "DemandFlow plenum CO2", "Air Quality")
        if is_autotemp_device(self.devtype):
            self._ensure(d, U_AT_WARNINGS, "Autotemp room configuration warnings", "Text", used=0)
        self._update_firmware_text()

    def _update_firmware_text(self):
        info = self.info or {}
        if not info:
            return
        installed = info.get("add-on_fwversion", "?")
        latest = info.get("add-on_latest_for_channel") or info.get("add-on_latest_fw") or "?"
        text = "%s (latest %s)" % (installed, latest)
        if str(info.get("add-on_fwupdate_available", "false")).lower() == "true":
            text += " update available"
        self._set(self.prefix, U_FIRMWARE, 0, text)

    # ---- status ----

    def _status_keys(self, status):
        keys = [k for k, v in status.items() if not isinstance(v, (dict, list))]
        if self.sensor_mode == "none":
            return []
        if self.sensor_mode == "nodiag":
            return [k for k in keys if not is_diagnostic(k)]
        if self.sensor_mode == "overview" and is_heatpump_device(self.devtype):
            return ithoapi.wpu_default_keys(keys)
        return keys

    def _sync_status_units(self, devid, status, keys):
        """Create missing status sensors and write their values; mapping lives in the unit options."""
        known = self._dynamic_units(devid, "itho_key", STATUS_UNIT_FIRST, STATUS_UNIT_LAST, overflow=True)
        for key in keys:
            value = status.get(key)
            if key not in known:
                if value is None or value == "not available":
                    continue
                typename, axis = classify(key, value)
                dev_id, unit = self._alloc_unit(devid, STATUS_UNIT_FIRST, STATUS_UNIT_LAST, overflow=True)
                if unit is None:
                    Domoticz.Error("No free unit left on %s for %s" % (devid, key))
                    break
                options = {"itho_key": key, "itho_type": typename}
                store_type = typename
                if typename in ("kWh", "Wh", "MWh"):
                    store_type = "kWh"
                if typename == "Custom":
                    options["Custom"] = "1;" + (axis or "").replace("_", "/")
                title, _unit = split_label(key)
                self._ensure(dev_id, unit, title, store_type, options=options, used=0 if is_diagnostic(key) else 1,
                             description=key if key != title else "")
                known[key] = {"dev": dev_id, "unit": unit, "type": typename}
                self._remember_unit(devid, key, dev_id, unit, typename)
            self._set_typed(known[key]["dev"], known[key]["unit"], known[key]["type"], value)

    def _on_status(self, data):
        self.speed = data.get("speed") or {}
        self.status = data.get("status") or {}
        lastcmd = data.get("lastcmd") or {}
        d = self.prefix
        self._sync_status_units(d, self.status, self._status_keys(self.status))
        if is_fan_device(self.devtype):
            cmd = str(lastcmd.get("command") or "")
            if cmd:
                self._set(d, U_LASTCMD, 0, "%s (%s)" % (cmd, lastcmd.get("source") or "?"))
                self._set_selector(d, U_FAN, self._main_fan_levels(), cmd)
            if not is_demandflow_device(self.devtype):
                pct = self._fan_percentage()
                if pct is not None:
                    self._set(d, U_FAN_SPEED, 0 if pct == 0 else (1 if pct >= 100 else 2), str(pct))
                # the add-on's own timer (PWM path) or the timer the unit reports in its status
                ms = self.speed.get("timer_remaining_ms")
                minutes = float(ms) / 60000.0 if ms is not None else None
                unit_minutes = remaining_timer_minutes(self.status)
                if unit_minutes is not None and (minutes is None or unit_minutes > minutes):
                    minutes = unit_minutes
                if minutes is not None:
                    self._set(d, U_TIMER_REMAINING, 0, "%.1f" % minutes)
        if is_heatpump_device(self.devtype):
            mode = ithoapi.wpu_mode(self.status)
            if mode is not None:
                self._set(d, U_WPU_MODE, 0, mode)
            comp = ithoapi.wpu_compressor_on(self.status)
            if comp is not None:
                self._set(d, U_WPU_COMPRESSOR, 1 if comp else 0, "On" if comp else "Off")
            el = ithoapi.wpu_element_on(self.status)
            if el is not None:
                self._set(d, U_WPU_ELEMENT, 1 if el else 0, "On" if el else "Off")
        if is_autotemp_device(self.devtype):
            self._update_rooms_values()
        # a timer preset on a remote selector falls back to the last fixed preset when it has run out
        self._refresh_remote_fans()

    def _fan_percentage(self):
        speed = self.speed.get("currentspeed")
        if speed:
            return min(int(round(speed / 2.55)), 100)
        val = self.status.get("Speed status")
        if val is not None and val != "not available":
            return min(int(round(float(val))), 100)
        return None if speed is None else 0

    # ---- remotes ----

    def _remote(self, kind, index):
        for r in (self.vremotes if kind == "vr" else self.remotes):
            if int(r.get("index", -1)) == index:
                return r
        return None

    def _remote_devid(self, kind, index):
        return "%s-%s%d" % (self.prefix, kind, index)

    def _on_remotes(self, data):
        self.remotes = data.get("rf") or []
        self.vremotes = data.get("vr") or []
        for kind, index in parse_selection(Parameters["Mode2"], self.remotes, self.vremotes, self.devtype):
            r = self._remote(kind, index)
            if r is None or is_empty_slot(r):
                continue
            devid = self._remote_devid(kind, index)
            presets = remote_presets(r)
            name = "%s %s" % ("Virtual remote" if kind == "vr" else "RF remote", r.get("name") or index)
            opts = _selector_options(presets)
            u = self._ensure(devid, U_REMOTE_FAN, name, "Selector Switch", options=opts)
            if u is not None and (u.Options or {}).get("LevelNames") != opts["LevelNames"]:
                u.Options = opts
                u.Update(Log=False)
            if u is not None and u.Name != name:
                u.Name = name
                u.Update(Log=False)
        self._refresh_remote_fans()
        for kind, index in parse_sensor_selection(Parameters["Mode3"], self.remotes, self.vremotes):
            r = self._remote(kind, index)
            if r is None or is_empty_slot(r):
                continue
            self._sync_remote_sensors(kind, index, r)
        joined = joined_rf_source_ids(self.remotes)
        if joined and not self.rf_polling:
            self.rf_polling = True
            self.poller.trigger("rfstatus")

    def _refresh_remote_fans(self):
        for kind, index in parse_selection(Parameters["Mode2"], self.remotes, self.vremotes, self.devtype):
            r = self._remote(kind, index)
            if r is None or is_empty_slot(r):
                continue
            devid = self._remote_devid(kind, index)
            last = r.get("last_cmd")
            if not last:
                continue
            presets = remote_presets(r)
            key = (kind, index)
            if key not in self.last_remote_preset:
                # after a plugin restart: the selector still holds the preset from before
                u = self._unit(devid, U_REMOTE_FAN)
                current = self._selector_preset(devid, U_REMOTE_FAN, u.sValue) if u is not None and u.sValue else None
                if current in ithoapi.PERSISTENT_PRESETS:
                    self.last_remote_preset[key] = current
            if last in ithoapi.PERSISTENT_PRESETS:
                self.last_remote_preset[key] = last
                self._set_selector(devid, U_REMOTE_FAN, presets, last)
            elif last in ithoapi.TIMER_PRESETS or last == "timer":
                remaining = remaining_timer_minutes(self.status)
                if remaining is None or remaining > 0:
                    self._set_selector(devid, U_REMOTE_FAN, presets, last)
                elif key in self.last_remote_preset:
                    self._set_selector(devid, U_REMOTE_FAN, presets, self.last_remote_preset[key])

    def _sync_remote_sensors(self, kind, index, r):
        caps = r.get("capabilities")
        if not isinstance(caps, dict):
            caps = {}
        type_caps = REMOTE_TYPE_CAPS.get(r.get("remtype"), ()) if kind == "rf" else ()
        devid = self._remote_devid(kind, index)
        rname = r.get("name") or str(index)
        thermostat = bool(caps.get("thermostat"))
        for cap, (unit, label, typename, _x) in REMOTE_CAP_UNITS.items():
            if cap not in type_caps and caps.get(cap) is None:
                continue
            if cap == "setpoint" and not thermostat:
                typename = "Temperature"
            name = "%s %s" % (rname, label.lower()) if cap != "lastcmdmsg" else "%s last command" % rname
            self._ensure(devid, unit, name, typename, used=0 if cap in ("battery", "lastcmdmsg") else 1,
                         description=("RF remote %s, writable setpoint" % rname) if (cap == "setpoint" and thermostat) else "")
            value = caps.get(cap)
            if cap == "lastcmdmsg":
                msg = caps.get("lastcmdmsg")
                if isinstance(msg, str) and msg.startswith("Itho"):
                    msg = msg[4:]
                value = msg
            elif cap == "pir":
                value = 1 if value else 0
            if value is not None:
                self._set_typed(devid, unit, typename, value)

    # ---- RF status sources (units joined through a SEND remote) ----

    def _on_rfstatus(self, data):
        for src in (data or {}).get("sources") or []:
            sid = str(src.get("id") or "")
            if not sid:
                continue
            devid = "%s-s%s" % (self.prefix, sid.replace(":", ""))
            values = src.get("data") or {}
            if not isinstance(values, dict):
                continue
            self._sync_status_units(devid, values, self._status_keys(values))

    # ---- kWh meters ----

    def _on_kwhmeters(self, data):
        if int((data or {}).get("enabled", 0) or 0) != 1:
            return
        for mid, m in ((data or {}).get("kwhmeters") or {}).items():
            if not isinstance(m, dict) or not m.get("configured", True) or not m.get("lastseen"):
                continue
            devid = "%s-kwh%s" % (self.prefix, mid.replace(",", ""))
            mname = m.get("name") or ("kWh meter " + mid)
            for counter in (1, 2, 3):
                key = "e%d_kwh" % counter
                if counter > 1 and not m.get(key):
                    continue
                self._ensure(devid, counter, "%s E%d" % (mname, counter), "kWh")
                self._set_typed(devid, counter, "kWh", m.get(key))
            self._ensure(devid, 4, "%s last reply" % mname, "Text", used=0)
            ts = m.get("lastseen")
            if ts:
                self._set(devid, 4, 0, datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S"))

    # ---- heat pump ----

    def _on_wpu_faults(self, data):
        d = self.prefix
        self._ensure(d, U_WPU_FAULT, "Heat pump fault", "Alert")
        self._ensure(d, U_WPU_FAULT_TEXT, "Heat pump current fault", "Text", used=0)
        state = (data or {}).get("state")
        text = (data or {}).get("fault") or ""
        active = [str(f.get("text") or f.get("code")) for f in (data or {}).get("active") or [] if isinstance(f, dict)]
        if state == "ok":
            self._set(d, U_WPU_FAULT, 1, "No fault")
        elif state == "fault":
            self._set(d, U_WPU_FAULT, 4, text or (", ".join(active) if active else "Fault"))
        else:
            self._set(d, U_WPU_FAULT, 0, "Unknown")
        self._set(d, U_WPU_FAULT_TEXT, 0, text or ("none" if state == "ok" else ""))

    # ---- Autotemp rooms ----

    def _on_rooms(self, data):
        state = (data or {}).get("state")
        if state == "none" and not self.rooms_refresh_requested:
            self.rooms_refresh_requested = True
            try:
                self.api.refresh_autotemp_rooms()
            except ApiError as err:
                Domoticz.Debug("Autotemp rooms refresh not started: %s" % err)
            state = "reading"
        self.poller.set_interval("rooms", INTERVAL_ROOMS_READING if state in ("none", "reading") else INTERVAL_ROOMS)
        warnings = (data or {}).get("warnings") or []
        self._set(self.prefix, U_AT_WARNINGS, 0, "; ".join(str(w) for w in warnings) if warnings else "none")
        if state not in ("ok", "partial"):
            return
        self.rooms = {}
        for r in (data or {}).get("rooms") or []:
            if isinstance(r, dict) and r.get("letter") and r.get("n"):
                self.rooms[str(r["letter"])] = r
        for letter, r in self.rooms.items():
            devid = "%s-rm%s" % (self.prefix, letter)
            rname = r.get("name") or ("Room " + letter)
            for _key, unit, label, typename in ROOM_UNITS:
                name = "%s %s" % (rname, label.lower())
                u = self._ensure(devid, unit, name, typename, description="Autotemp room %s (thermostat %s)" % (letter, r.get("n")))
                if u is not None and u.Name != name:
                    u.Name = name
                    u.Update(Log=False)
        self._update_rooms_values()

    def _update_rooms_values(self):
        for letter, r in self.rooms.items():
            devid = "%s-rm%s" % (self.prefix, letter)
            for key, unit, _label, typename in ROOM_UNITS:
                self._set_typed(devid, unit, typename, self.status.get(key.format(n=r.get("n"))))

    # ---- DemandFlow zones ----

    def _on_zones(self, data):
        d = self.prefix
        text = (data or {}).get("status_text")
        if text is None and (data or {}).get("status") is not None:
            text = str(data.get("status"))
        if text is not None:
            extra = []
            if data.get("setting_text") is not None:
                extra.append(str(data["setting_text"]))
            if data.get("fault_text") not in (None, "none"):
                extra.append("fault: %s" % data["fault_text"])
            self._set(d, U_DF_STATUS, 0, text + (" (%s)" % ", ".join(extra) if extra else ""))
        self._set_typed(d, U_DF_PLENUM_CO2, "Air Quality", (data or {}).get("plenum_co2"))
        for z in (data or {}).get("zones") or []:
            if not isinstance(z, dict) or not z.get("zone"):
                continue
            if not any(z.get(k) for k in ("co2", "valve", "flow", "rh")):
                continue
            n = int(z["zone"])
            devid = "%s-z%02d" % (self.prefix, n)
            zname = z.get("name") or z.get("unit_name") or ("Zone %d" % n)
            for spec in ZONE_UNITS:
                key, unit, label, typename = spec[:4]
                if z.get(key) is None:
                    continue
                name = "%s %s" % (zname, label.lower())
                options = {"Custom": "1;" + spec[4]} if typename == "Custom" else None
                u = self._ensure(devid, unit, name, typename, options=options,
                                 description="DemandFlow zone %d (%s)" % (n, z.get("unit_name") or "zone"))
                if u is not None and u.Name != name:
                    u.Name = name
                    u.Update(Log=False)
                self._set_typed(devid, unit, typename, z.get(key))

    # ---- settings ----

    def _on_settings(self, data):
        self.settings = (data or {}).get("settings") or {}
        d = self.prefix
        known = self._dynamic_units(d, "itho_setting", SETTING_UNIT_FIRST, SETTING_UNIT_LAST)
        for index, s in self.settings.items():
            label = s.get("label")
            if not label or s.get("current") is None:
                continue
            if label not in known:
                _dev, unit = self._alloc_unit(d, SETTING_UNIT_FIRST, SETTING_UNIT_LAST)
                if unit is None:
                    Domoticz.Error("No free unit left for setting %s" % label)
                    break
                title, _unit = split_label(label)
                self._ensure(d, unit, "Setting " + title, "Set Point", options={"itho_setting": label, "itho_type": "Set Point"},
                             description="Itho setting %d: %s, range %s to %s" % (index, label, s.get("minimum"), s.get("maximum")))
                known[label] = {"dev": d, "unit": unit, "type": "Set Point"}
                self._remember_unit(d, label, d, unit, "Set Point")
            self._set_typed(d, known[label]["unit"], "Set Point", s.get("current"))

    def _setting_for_unit(self, unit):
        known = self._dynamic_units(self.prefix, "itho_setting", SETTING_UNIT_FIRST, SETTING_UNIT_LAST)
        label = next((k for k, v in known.items() if int(v["unit"]) == unit), None)
        for index, s in self.settings.items():
            if s.get("label") == label:
                return index, s
        return None, None

    # ---- commands ----

    def _command(self, devid, unit, command, level):
        if devid == self.prefix:
            self._main_command(unit, command, level)
            return
        if devid.startswith(self.prefix + "-vr") or devid.startswith(self.prefix + "-rf"):
            kind = devid[len(self.prefix) + 1:len(self.prefix) + 3]
            index = int(devid[len(self.prefix) + 3:])
            self._remote_command(kind, index, unit, command, level)
            return
        Domoticz.Log("No command handler for %s/%d" % (devid, unit))

    def _main_command(self, unit, command, level):
        d = self.prefix
        if unit == U_FAN:
            if command == "Off":
                return
            preset = self._selector_preset(d, U_FAN, level)
            if not preset:
                return
            if self.use_rf:
                self.api.send_rf_command(preset, main_fan_rf_index(self.remotes))
            else:
                self.api.send_command(preset)
            self._set(d, U_FAN, 1, str(level))
            self.poller.trigger("status", 2)
        elif unit == U_FAN_SPEED:
            if command == "Off":
                pct = 0
            elif command == "On":
                pct = 100
            else:
                pct = max(0, min(100, int(level)))
            if self.use_rf:
                idx = main_fan_rf_index(self.remotes)
                fi = str(self.status.get("FanInfo") or self.status.get("fan-info") or "").strip().lower()
                if fi != "auto":
                    self.api.send_rf_command("auto", idx)
                self.api.send_rf_demand(pct * 2, index=idx)
            else:
                self.api.set_speed(int(math.ceil(pct * 2.55)))
            self._set(d, U_FAN_SPEED, 0 if pct == 0 else (1 if pct >= 100 else 2), str(pct))
            self.poller.trigger("status", 2)
        elif unit == U_TIMER_DURATION:
            minutes = max(1, min(255, int(round(float(level)))))
            self._set(d, U_TIMER_DURATION, 0, "%.1f" % minutes)
        elif unit == U_START_TIMER:
            u = self._unit(d, U_TIMER_DURATION)
            minutes = int(round(float(u.sValue))) if u is not None and u.sValue else 30
            minutes = max(1, min(255, minutes))
            if self.use_rf:
                self.api.send_rf_command("timer", main_fan_rf_index(self.remotes), duration=minutes)
            else:
                self.api.send_command("timer", duration=minutes)
            Domoticz.Log("Timer of %d minutes started" % minutes)
            self.poller.trigger("status", 2)
        elif unit == U_REBOOT:
            self.api.reboot()
            Domoticz.Log("Add-on reboot requested")
        elif unit == U_WPU_OUTSIDE:
            temp = round(float(level), 1)
            self.api.set_wpu_outside_temp(temp)
            self._set(d, U_WPU_OUTSIDE, 0, "%.1f" % temp)
        elif unit in WPU_SWITCHES:
            label, index, on, off = WPU_SWITCHES[unit]
            value, checked = on if command == "On" else off
            self.api.set_wpu_manual_control(index, value, checked)
            self._set(d, unit, 1 if command == "On" else 0, command)
        elif SETTING_UNIT_FIRST <= unit <= SETTING_UNIT_LAST:
            index, s = self._setting_for_unit(unit)
            if index is None:
                Domoticz.Error("Setting of unit %d is no longer activated on the add-on" % unit)
                return
            value = float(level)
            lo, hi = num(s.get("minimum")), num(s.get("maximum"))
            if lo is not None:
                value = max(lo, value)
            if hi is not None:
                value = min(hi, value)
            if all(isinstance(s.get(k), int) or (isinstance(s.get(k), float) and s[k] == int(s[k])) for k in ("current", "minimum", "maximum") if s.get(k) is not None):
                value = int(round(value))
            self.api.set_setting(index, value)
            try:
                s_new = self.api.get_setting(index)
                self.settings[index] = s_new
                self._set_typed(d, unit, "Set Point", s_new.get("current"))
            except ApiError:
                self._set_typed(d, unit, "Set Point", value)
            Domoticz.Log("Setting %d (%s) set to %s" % (index, s.get("label"), value))
        elif unit in (U_WPU_COMPRESSOR, U_WPU_ELEMENT):
            Domoticz.Log("Compressor and element are read only")
        else:
            Domoticz.Debug("Unit %d of the add-on takes no commands" % unit)

    def _remote_command(self, kind, index, unit, command, level):
        devid = self._remote_devid(kind, index)
        r = self._remote(kind, index) or {}
        if unit == U_REMOTE_FAN:
            if command == "Off":
                return
            preset = self._selector_preset(devid, U_REMOTE_FAN, level)
            if not preset:
                return
            if kind == "vr":
                self.api.send_vremote_command(preset, index)
            else:
                self.api.send_rf_command(preset, index)
            self._set(devid, U_REMOTE_FAN, 1, str(level))
            self.poller.trigger("remotes", 1)
        elif unit == REMOTE_CAP_UNITS["setpoint"][0] and (r.get("capabilities") or {}).get("thermostat"):
            setpoint = round(float(level) * 2) / 2.0
            self.api.set_rf_setpoint(index, setpoint)
            self._set(devid, unit, 0, "%.1f" % setpoint)
            self.poller.trigger("remotes", 3)
        else:
            Domoticz.Debug("Unit %d of remote %s takes no commands" % (unit, devid))


global _plugin
_plugin = IthoPlugin()


def onStart():
    global _plugin
    _plugin.onStart()


def onStop():
    global _plugin
    _plugin.onStop()


def onConnect(Connection, Status, Description):
    pass


def onMessage(Connection, Data):
    pass


def onCommand(DeviceID, Unit, Command, Level, Color):
    global _plugin
    _plugin.onCommand(DeviceID, Unit, Command, Level, Color)


def onNotification(Name, Subject, Text, Status, Priority, Sound, ImageFile):
    pass


def onDisconnect(Connection):
    pass


def onHeartbeat():
    global _plugin
    _plugin.onHeartbeat()
