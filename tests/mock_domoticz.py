"""A stand-in for Domoticz's DomoticzEx module, enough to run plugin.py outside Domoticz.

Devices is a dict DeviceID -> Device with .Units (unit number -> Unit), like the extended
plugin framework. Unit.Update() prints the change. Nothing is persisted.
"""

import sys
import types

LOG = []


def _log(level, text):
    line = "%s: %s" % (level, text)
    LOG.append(line)
    print(line)


def Log(text):
    _log("Log", text)


def Status(text):
    _log("Status", text)


def Error(text):
    _log("Error", text)


def Debug(text):
    _log("Debug", text)


def Debugging(level):
    _log("Debug", "Debugging level %s" % level)


def Heartbeat(seconds):
    _log("Debug", "Heartbeat every %s s" % seconds)


class Device:
    def __init__(self, device_id):
        self.DeviceID = device_id
        self.Units = {}


class Unit:
    _types = {
        "Temperature": (80, 5, 0), "Humidity": (81, 1, 0), "Percentage": (243, 6, 0), "Air Quality": (249, 1, 0),
        "kWh": (243, 29, 0), "Pressure": (243, 9, 0), "Custom": (243, 31, 0), "Text": (243, 19, 0),
        "Alert": (243, 22, 0), "Selector Switch": (244, 62, 18), "Dimmer": (244, 73, 7), "Switch": (244, 73, 0),
        "Push On": (244, 73, 9), "Set Point": (242, 1, 0),
    }

    def __init__(self, Name, DeviceID, Unit, TypeName=None, Type=0, Subtype=0, Switchtype=0, Options=None,
                 Image=0, Used=0, Description=""):
        self.Name = Name
        self.DeviceID = DeviceID
        self.Unit = Unit
        self.TypeName = TypeName
        self.Type, self.SubType, self.SwitchType = self._types.get(TypeName, (Type, Subtype, Switchtype))
        self.Options = dict(Options or {})
        self.Image = Image
        self.Used = Used
        self.Description = Description
        self.nValue = 0
        self.sValue = ""
        self.TimedOut = 0
        self.LastUpdate = ""

    def Create(self):
        devices = _plugin_module().Devices
        dev = devices.setdefault(self.DeviceID, Device(self.DeviceID))
        if self.Unit in dev.Units:
            raise ValueError("unit exists")
        dev.Units[self.Unit] = self
        _log("Debug", "Create %s/%d '%s' %s opts=%s" % (self.DeviceID, self.Unit, self.Name, self.TypeName, self.Options))

    def Update(self, Log=False, **kwargs):
        _log("Debug", "Update %s/%d '%s' n=%s s=%r" % (self.DeviceID, self.Unit, self.Name, self.nValue, self.sValue))

    def Delete(self):
        del _plugin_module().Devices[self.DeviceID].Units[self.Unit]

    def Touch(self):
        pass


_module_ref = {}


def _plugin_module():
    return _module_ref["plugin"]


def install():
    """Register this module as DomoticzEx so plugin.py imports it."""
    mod = types.ModuleType("DomoticzEx")
    for name in ("Log", "Status", "Error", "Debug", "Debugging", "Heartbeat", "Unit", "Device"):
        setattr(mod, name, globals()[name])
    sys.modules["DomoticzEx"] = mod
    return mod


def bind(plugin_module, parameters):
    """Give the plugin module its Devices and Parameters globals."""
    _module_ref["plugin"] = plugin_module
    plugin_module.Devices = {}
    plugin_module.Parameters = dict(parameters)
