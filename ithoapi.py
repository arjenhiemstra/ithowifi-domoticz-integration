"""REST client, poller and value helpers for the IthoWiFi Domoticz plugin.

No Domoticz imports here, so this module runs and tests on its own. The REST API is
/api/v2 of the NRG.Watch add-on, the same calls the Home Assistant integration makes.
"""

import base64
import json
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API_SPEED = "/api/v2/speed"
API_ITHOSTATUS = "/api/v2/ithostatus"
API_DEVICEINFO = "/api/v2/deviceinfo"
API_LASTCMD = "/api/v2/lastcmd"
API_REMOTES = "/api/v2/remotes"
API_VREMOTES = "/api/v2/vremotes"
API_RFSTATUS = "/api/v2/rfstatus"
API_SETTINGS = "/api/v2/settings"
API_COMMAND = "/api/v2/command"
API_VREMOTE = "/api/v2/vremote"
API_RF_COMMAND = "/api/v2/rfremote/command"
API_RF_DEMAND = "/api/v2/rfremote/demand"
API_RF_SETPOINT = "/api/v2/rfremote/setpoint"
API_DEBUG = "/api/v2/debug"
API_OTA = "/api/v2/ota"
API_KWHMETERS = "/api/v2/kwhmeters"
API_WPU_FAULTS = "/api/v2/wpu/faults"
API_WPU_OUTSIDE_TEMP = "/api/v2/wpu/outside_temp"
API_WPU_MANUAL_CONTROL = "/api/v2/wpu/manual_control"
API_AUTOTEMP_ROOMS = "/api/v2/autotemp/rooms"
API_AUTOTEMP_ROOMS_REFRESH = "/api/v2/autotemp/rooms/refresh"
API_DEMANDFLOW_ZONES = "/api/v2/demandflow/zones"

REMFUNC_RECEIVE = 1
REMFUNC_VREMOTE = 2
REMFUNC_MONITOR = 3
REMFUNC_SEND = 5

PERSISTENT_PRESETS = ("low", "medium", "high", "auto", "autonight", "away")
TIMER_PRESETS = ("timer1", "timer2", "timer3", "cook30", "cook60")
# status fields that carry a running timer, with the factor to minutes
TIMER_STATUS_KEYS = (
    ("RemainingTime (min)", 1.0),
    ("remaining-time_min", 1.0),
    ("Remaining override timer (Sec)", 1.0 / 60.0),
    ("remaining-override-timer_sec", 1.0 / 60.0),
)

UNKNOWN_DEVTYPES = ("Unknown", "Unkown device type", "Generic Itho device")


class ApiError(Exception):
    """The add-on answered with an error."""


class ApiConnectionError(ApiError):
    """The add-on could not be reached."""


class ApiNotFoundError(ApiError):
    """The endpoint does not exist on this firmware (HTTP 404)."""


def is_fan_device(devtype):
    if not devtype:
        return True
    return not any(t in devtype for t in ("Heatpump", "AutoTemp"))


def is_heatpump_device(devtype):
    return bool(devtype) and "Heatpump" in devtype


def is_autotemp_device(devtype):
    return bool(devtype) and "AutoTemp" in devtype


def is_demandflow_device(devtype):
    return bool(devtype) and "DemandFlow" in devtype


def is_cook_device(devtype):
    return bool(devtype) and ("DemandFlow" in devtype or "QualityFlow" in devtype)


def is_empty_slot(remote):
    rid = remote.get("id") or [0, 0, 0]
    return all(int(b) == 0 for b in rid[:3])


def remote_presets(remote, fallback=("low", "medium", "high")):
    """Presets of a remote as the firmware lists them (3.1.0-beta4+), known ones only."""
    raw = remote.get("presets") or ""
    allowed = set(PERSISTENT_PRESETS) | set(TIMER_PRESETS)
    out = [p.strip() for p in raw.split(",") if p.strip() in allowed]
    return out or list(fallback)


def remaining_timer_minutes(status):
    """Running timer in minutes from the status, None when the unit does not report one."""
    for key, factor in TIMER_STATUS_KEYS:
        val = (status or {}).get(key)
        if val is None or val == "not available":
            continue
        try:
            return float(val) * factor
        except (TypeError, ValueError):
            continue
    return None


def main_fan_rf_index(remotes):
    """Index of the first configured SEND remote, 0 when there is none."""
    for r in remotes or []:
        if r.get("remfunc") == REMFUNC_SEND and not is_empty_slot(r):
            return int(r.get("index", 0))
    return 0


def joined_rf_source_ids(remotes):
    """Status source ids ("AA:BB:CC") of units joined through a SEND remote."""
    ids = set()
    for r in remotes or []:
        if r.get("remfunc") != REMFUNC_SEND:
            continue
        dest = r.get("destid") or [0, 0, 0]
        if len(dest) == 3 and any(dest):
            ids.add("%02X:%02X:%02X" % (dest[0], dest[1], dest[2]))
    return ids


def num(value):
    """Float of a status value, None when it is not a number."""
    if value is None or value == "not available" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class IthoApi:
    """Blocking HTTP client for the add-on's REST API."""

    def __init__(self, host, port=80, username=None, password=None, timeout=10):
        self.host = host
        self.port = int(port or 80)
        self.timeout = timeout
        self._auth = None
        if username and password:
            token = base64.b64encode(("%s:%s" % (username, password)).encode()).decode()
            self._auth = "Basic " + token
        self._lock = threading.Lock()

    @property
    def base_url(self):
        if self.port == 80:
            return "http://%s" % self.host
        return "http://%s:%d" % (self.host, self.port)

    def request(self, method, path, body=None, params=None):
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if self._auth:
            headers["Authorization"] = self._auth
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        # one request at a time: the add-on is a small embedded web server
        with self._lock:
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read()
            except urllib.error.HTTPError as err:
                if err.code == 401:
                    raise ApiError("authentication failed")
                if err.code == 404:
                    raise ApiNotFoundError("endpoint not found: %s" % path)
                try:
                    text = err.read().decode(errors="replace")
                except Exception:
                    text = ""
                raise ApiError("HTTP %d on %s %s" % (err.code, method, path + (": " + text if text else "")))
            except (urllib.error.URLError, OSError, TimeoutError) as err:
                raise ApiConnectionError("%s not reachable: %s" % (self.host, err))
        try:
            doc = json.loads(raw.decode(errors="replace"))
        except ValueError:
            raise ApiError("no JSON on %s" % path)
        if not isinstance(doc, dict):
            raise ApiError("unexpected answer on %s" % path)
        if doc.get("status") not in (None, "success", "ok", "OK"):
            d = doc.get("data") or {}
            reason = d.get("failreason") if isinstance(d, dict) else None
            raise ApiError(reason or doc.get("message") or "request failed")
        data = doc.get("data", {})
        return data if isinstance(data, dict) else {}

    # reads
    def get_deviceinfo(self):
        d = self.request("GET", API_DEVICEINFO)
        return d.get("deviceinfo", d)

    def get_status(self):
        d = self.request("GET", API_ITHOSTATUS)
        return d.get("ithostatus", d)

    def get_speed(self):
        return self.request("GET", API_SPEED)

    def get_lastcmd(self):
        d = self.request("GET", API_LASTCMD)
        return d.get("lastcmd", d)

    def get_remotes(self):
        return self.request("GET", API_REMOTES).get("remotes", [])

    def get_vremotes(self):
        return self.request("GET", API_VREMOTES).get("vremotesinfo", [])

    def get_rfstatus(self, name=None, source_id=None):
        params = None
        if source_id:
            params = {"id": source_id}
        elif name:
            params = {"name": name}
        d = self.request("GET", API_RFSTATUS, params=params)
        rf = d.get("rfstatus", d)
        if source_id and "sources" in rf:
            rf = next((s for s in rf["sources"] if str(s.get("id", "")).upper() == source_id.upper()), {})
        if (name or source_id) and "data" in rf:
            return rf.get("data", {})
        return rf

    def get_kwhmeters(self):
        return self.request("GET", API_KWHMETERS)

    def get_wpu_faults(self):
        return self.request("GET", API_WPU_FAULTS)

    def get_autotemp_rooms(self):
        return self.request("GET", API_AUTOTEMP_ROOMS)

    def refresh_autotemp_rooms(self):
        return self.request("POST", API_AUTOTEMP_ROOMS_REFRESH)

    def get_demandflow_zones(self):
        return self.request("GET", API_DEMANDFLOW_ZONES)

    def get_settings_activated(self):
        return self.request("GET", API_SETTINGS)

    def get_setting(self, index):
        return self.request("GET", API_SETTINGS, params={"index": index})

    def get_ota(self):
        d = self.request("GET", API_OTA)
        return d.get("ota", d)

    # writes
    def set_setting(self, index, value):
        return self.request("PUT", API_SETTINGS, body={"index": index, "value": value})

    def send_command(self, command, duration=None):
        """Named fan command; falls back to virtual remote 0 when the unit has no PWM path."""
        body = {"command": command}
        if duration is not None:
            body["duration"] = duration
        try:
            return self.request("POST", API_COMMAND, body=body)
        except ApiError as err:
            if isinstance(err, ApiConnectionError):
                raise
            return self.send_vremote_command(command, duration=duration)

    def set_speed(self, speed):
        try:
            return self.request("POST", API_COMMAND, body={"speed": int(speed)})
        except ApiError as err:
            if isinstance(err, ApiConnectionError):
                raise
            if speed < 1:
                preset = "away"
            elif speed < 86:
                preset = "low"
            elif speed < 171:
                preset = "medium"
            else:
                preset = "high"
            return self.send_vremote_command(preset)

    def send_vremote_command(self, command, index=0, duration=None):
        body = {"command": command, "index": index}
        if duration is not None:
            body["duration"] = duration
        return self.request("POST", API_VREMOTE, body=body)

    def send_rf_command(self, command, index=0, duration=None):
        body = {"command": command, "index": index}
        if duration is not None:
            body["duration"] = duration
        return self.request("POST", API_RF_COMMAND, body=body)

    def send_rf_demand(self, demand, zone=0, index=0):
        return self.request("POST", API_RF_DEMAND, body={"demand": demand, "zone": zone, "index": index})

    def set_rf_setpoint(self, index, setpoint):
        return self.request("POST", API_RF_SETPOINT, body={"index": index, "setpoint": setpoint})

    def set_wpu_outside_temp(self, temp):
        return self.request("POST", API_WPU_OUTSIDE_TEMP, body={"temp": temp})

    def set_wpu_manual_control(self, index, value, checked, datatype=0):
        return self.request(
            "POST", API_WPU_MANUAL_CONTROL,
            body={"index": index, "datatype": datatype, "value": value, "checked": checked},
        )

    def set_demandflow_zone_names(self, names):
        return self.request("PUT", API_DEMANDFLOW_ZONES, body={"names": names})

    def reboot(self):
        return self.request("POST", API_DEBUG, body={"action": "reboot"})


class Poller(threading.Thread):
    """Runs the API reads on their own intervals and hands the results to a queue.

    Domoticz calls may only happen on the plugin thread, so this thread never touches
    Domoticz: the plugin drains `results` in onHeartbeat. Each result is a tuple
    (task name, data, exception or None).
    """

    def __init__(self, results):
        threading.Thread.__init__(self, name="IthoWiFiPoller", daemon=True)
        self.results = results
        self._tasks = {}
        self._lock = threading.Lock()
        self._stop_event = threading.Event()

    def add(self, name, interval, fn, first_delay=0):
        with self._lock:
            self._tasks[name] = {"interval": interval, "fn": fn, "next": time.time() + first_delay, "on": True}

    def trigger(self, name, delay=0):
        with self._lock:
            t = self._tasks.get(name)
            if t:
                t["next"] = time.time() + delay
                t["on"] = True

    def disable(self, name):
        with self._lock:
            t = self._tasks.get(name)
            if t:
                t["on"] = False

    def set_interval(self, name, interval):
        with self._lock:
            t = self._tasks.get(name)
            if t:
                t["interval"] = interval
                t["next"] = min(t["next"], time.time() + interval)

    def enabled(self, name):
        with self._lock:
            t = self._tasks.get(name)
            return bool(t and t["on"])

    def run(self):
        while not self._stop_event.is_set():
            now = time.time()
            due = []
            with self._lock:
                for name, t in self._tasks.items():
                    if t["on"] and t["next"] <= now:
                        due.append((name, t["fn"]))
                        t["next"] = now + t["interval"]
            for name, fn in due:
                if self._stop_event.is_set():
                    break
                try:
                    self.results.put((name, fn(), None))
                except Exception as err:  # noqa: BLE001
                    self.results.put((name, None, err))
            self._stop_event.wait(0.5)

    def stop(self, timeout=15):
        self._stop_event.set()
        if self.is_alive():
            self.join(timeout)


# ---- value classification, the rules of the Home Assistant integration ----

DIAGNOSTIC_KEYS = {
    "Internal fault", "Error", "Total operation (hours)", "Startup counter", "Frost cycle",
    "SpeedCap", "Selection", "AirQbased on",
}
_DIAGNOSTIC_KW = (
    "error", "fault", "alarm", "warning", "byte", "retry", "blocked", "spare input", "blockage",
    "task active", "internal fault", "dirty", "fault code",
)
_ENUM_KW = (
    "status", "condition", "selection", "mode", "phase", "faninfo", "operating phase", "control mode",
    "operating mode", "actual mode", "selected mode", "measurement method", "speedcap", "sub_status",
)

# normalized unit -> (Domoticz type, axis label)
_UNIT_TYPES = {
    "°c": ("Temperature", "°C"), "c": ("Temperature", "°C"), "degc": ("Temperature", "°C"),
    "%rh": ("Humidity", "%"),
    "%": ("Percentage", "%"),
    "ppm": ("Air Quality", "ppm"),
    "kwh": ("kWh", "kWh"), "wh": ("Wh", "Wh"), "mwh": ("MWh", "MWh"),
    "bar": ("Pressure", "Bar"),
}
_SUFFIX_TYPES = {
    "_kwh": ("kWh", "kWh"), "_mwh": ("MWh", "MWh"), "_c": ("Temperature", "°C"), "_bar": ("Pressure", "Bar"),
    "_perc": ("Percentage", "%"), "_ppm": ("Air Quality", "ppm"),
}
_SUFFIX_UNITS = {"_k": "K", "_a": "A", "_pls": "pls", "_h": "h", "_min": "min", "_sec": "s", "_m3h": "m3/h",
                 "_lh": "l/h", "_lthr": "l/h", "_rpm": "rpm"}


def _normalize_unit(unit_raw):
    u = unit_raw.strip().lower().rstrip(".").replace("_", "/")
    u = re.sub(r"\s*/\s*", "/", u)
    if " " in u:
        parts = u.split()
        if len(parts) == 2 and parts[0] in ("l", "m3", "kg", "lt"):
            u = parts[0] + "/" + parts[1]
        else:
            u = u.replace(" ", "")
    return u


def split_label(label):
    """("Outside temp", "°C") from "Outside temp (°C)"; unit "" without parentheses."""
    a, b = label.rfind("("), label.rfind(")")
    if a > 0 and b > a:
        return label[:a].strip(), label[a + 1:b].strip()
    return label, ""


def is_diagnostic(key):
    if key in DIAGNOSTIC_KEYS:
        return True
    lower = re.sub(r"\s*\([^)]*\)\s*$", "", key.lower())
    return any(w in lower for w in _DIAGNOSTIC_KW)


def _looks_boolean(value):
    if isinstance(value, bool):
        return True
    return isinstance(value, str) and value.lower() in ("yes", "no", "on", "off", "true", "false", "ok", "nok")


def classify(key, value):
    """Domoticz device type for a status key: (type, axis label).

    Types: Temperature, Humidity, Percentage, Air Quality, kWh, Wh, MWh (kWh device fed
    in Wh), Pressure, Custom (numeric with an axis label), Text.
    """
    title, unit = split_label(key)
    lower_title = title.lower()
    if lower_title == "speed status":  # the 31DA fan speed in percent, not an enum
        return ("Percentage", "%")
    is_enum = any(w in lower_title for w in _ENUM_KW)
    if unit:
        norm = _normalize_unit(unit)
        if norm == "%" and ("humidity" in lower_title or lower_title.startswith("rh ") or lower_title == "rh"):
            norm = "%rh"
        if norm in _UNIT_TYPES and not is_enum:
            return _UNIT_TYPES[norm]
        if num(value) is not None or value is None:
            return ("Custom", unit)
        return ("Text", "")
    key_lower = key.lower()
    for suffix, t in _SUFFIX_TYPES.items():
        if key_lower.endswith(suffix) and not is_enum:
            return t
    for suffix, label in _SUFFIX_UNITS.items():
        if key_lower.endswith(suffix):
            return ("Custom", label)
    if is_enum or _looks_boolean(value) or (value is not None and num(value) is None):
        return ("Text", "")
    if key_lower in ("temp", "temperature") or key_lower.endswith((" temp", " setp", " temperature", " setpoint")):
        return ("Temperature", "°C")
    if key_lower in ("hum", "humidity"):
        return ("Humidity", "%")
    if key_lower in ("co2", "co2level"):
        return ("Air Quality", "ppm")
    return ("Custom", "")


# ---- heat pump helpers, the rules of the add-on's landing page ----

WPD = {
    "outside": ["Outside temp (°C)"],
    "room": ["Room temp (°C)"],
    "roomSet": ["Requested room temp (°C)"],
    "chSup": ["CV supply temp (°C)", "HP supply temperature (°C)"],
    "chRet": ["CV return temp (°C)", "HP return temperature (°C)"],
    "chFlow": ["Flow sensor (lt_hr)"],
    "chPress": ["CV pressure (Bar)"],
    "chPump": ["Cv pump (%)", "Pump speed"],
    "srcIn": ["Temp from source (°C)"],
    "srcOut": ["Temp to source (°C)"],
    "srcPump": ["Well pump (%)"],
    "dhwTop": ["Boiler temp up (°C)"],
    "dhwBot": ["Boiler temp down (°C)"],
    "dhwPump": ["Boiler pump (%)"],
    "demand": ["Heat demand total (%)", "Heat demand thermost. (%)"],
    "compSpeed": ["Compressor speed (Hz)"],
    "compOn": ["Compressor"],
    "fan": ["Fan speed (rpm)"],
    "zoneReq": ["Request OT zone 1"],
    "superheat": ["Super heating (°C)"],
    "exv": ["EXV expansion valve position (steps)", "Expansion valve position (steps)", "Expansion valve (pls)"],
    "mixTemp": ["HP mix temperature (°C)"],
    "hxWater": ["Water side heat exchanger temperature (°C)"],
    "hxAir": ["Air side heat exchanger temperature (°C)"],
    "airTemp": ["Measured air mix temperature (°C)"],
    "hpMode": ["HP mode"],
    "compCur": ["Compressor current (A)"],
    "evap": ["Evaporator temp (°C)", "Calculated evaporation temp CV (°C)"],
    "suction": ["Suction gas temp (°C)", "Suction temperature (°C)"],
    "cond": ["Calculated CV condensation temp (°C)"],
    "discharge": ["Compressed gas temp (°C)", "Discharge temperature (°C)"],
    "element": ["Element"],
    "status5g": ["Status", "HP state"],
    "eCh": ["E-consumption during heating (kWh)", "E-consumption heating (kWh)"],
    "eDhw": ["E-consumption during DHW (kWh)", "E-consumption DHW (kWh)"],
    "eCool": ["E-consumption during cooling (kWh)", "E-consumption cooling (kWh)"],
    "eStandby": ["E-consumption during stand-by (kWh)", "E-consumption stand-by (kWh)"],
    "eSrcOut": ["Energy out of source (MWh)"],
    "eSrcIn": ["Energy returned to source (MWh)"],
    "hComp": ["Compressor on (h)"],
    "nComp": ["Compressor starts"],
    "hCh": ["CH mode (h)"],
    "hDhw": ["DHW mode (h)"],
}
STATUS5G = ["Init", "Off", "Heating", "Hot water", "Cooling", "Venting"]


def slug(label):
    """Normalized key of a status label, as the add-on writes it with "Normalize keys" on."""
    title, unit = split_label(label)
    s = "-".join(title.lower().split(" "))
    if unit:
        u = "perc" if unit == "%" else re.sub(r"[^a-z0-9]", "", unit.lower())
        s += "_" + u
    return s


def wpu_pick(status, name):
    for key in WPD.get(name, []):
        if key in status:
            return status[key]
        sl = slug(key)
        if sl in status:
            return status[sl]
    return None


def wpu_mode(status):
    """Mode text of a heat pump, None when the unit does not report one."""
    raw = num(wpu_pick(status, "status5g"))
    if raw is None:
        hp_mode = wpu_pick(status, "hpMode")
        return ("Mode %s" % hp_mode) if hp_mode is not None else None
    code = int(raw)
    return STATUS5G[code] if 0 <= code < len(STATUS5G) else "Status %d" % code


def wpu_compressor_on(status):
    on = num(wpu_pick(status, "compOn"))
    if on is not None:
        return on > 0
    speed = num(wpu_pick(status, "compSpeed"))
    return None if speed is None else speed > 0


def wpu_element_on(status):
    on = num(wpu_pick(status, "element"))
    return None if on is None else on > 0


def wpu_default_keys(available):
    """Status keys a heat pump gets by default: the values of the system overview."""
    wanted = set(k for keys in WPD.values() for k in keys)
    wanted |= set(slug(k) for k in list(wanted))
    return [k for k in available if k in wanted]


def parse_selection(text, remotes, vremotes, devtype):
    """"auto" / "all" / "none" / "vr:0,rf:1" to a list of (kind, index).

    auto: every configured virtual remote and SEND remote on a DemandFlow, nothing elsewhere.
    """
    text = (text or "auto").strip().lower()
    if text in ("none", "no", "0", ""):
        return []
    if text in ("all", "auto"):
        if text == "auto" and not is_demandflow_device(devtype):
            return []
        out = []
        for vr in vremotes or []:
            if not is_empty_slot(vr):
                out.append(("vr", int(vr.get("index", 0))))
        for rf in remotes or []:
            if not is_empty_slot(rf) and rf.get("remfunc") == REMFUNC_SEND:
                out.append(("rf", int(rf.get("index", 0))))
        return out
    out = []
    for part in re.split(r"[,; ]+", text):
        if ":" not in part:
            continue
        kind, idx = part.split(":", 1)
        if kind in ("vr", "rf") and idx.isdigit():
            out.append((kind, int(idx)))
    return out


def parse_sensor_selection(text, remotes, vremotes):
    """"all" / "none" / "rf:0,vr:1" for the per remote sensors; all = every configured remote."""
    text = (text or "all").strip().lower()
    if text in ("none", "no", "0", ""):
        return []
    if text == "all":
        out = []
        for rf in remotes or []:
            if not is_empty_slot(rf):
                out.append(("rf", int(rf.get("index", 0))))
        for vr in vremotes or []:
            if not is_empty_slot(vr):
                out.append(("vr", int(vr.get("index", 0))))
        return out
    return parse_selection(text, remotes, vremotes, None)
