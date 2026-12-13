"""Run plugin.py against a real add-on without Domoticz.

    python3 tests/run_offline.py <ip> [seconds] [command ...]

A command is "DeviceID/Unit/Command/Level", e.g. "itho-B48488-vr0/1/Set Level/20". Commands run
after the first poll results are in; the run ends with a table of all units.
"""

import importlib.util
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mock_domoticz  # noqa: E402

mock_domoticz.install()
spec = importlib.util.spec_from_file_location("plugin", os.path.join(HERE, "..", "plugin.py"))
plugin = importlib.util.module_from_spec(spec)
params = {
    "Address": sys.argv[1] if len(sys.argv) > 1 else "192.168.84.83",
    "Port": "80", "Username": "", "Password": "",
    "Mode1": os.environ.get("MODE1", "all"), "Mode2": os.environ.get("MODE2", "all"),
    "Mode3": os.environ.get("MODE3", "all"), "Mode4": os.environ.get("MODE4", ""),
    "Mode5": os.environ.get("MODE5", "off"), "Mode6": os.environ.get("MODE6", "2"),
    "HomeFolder": os.path.join(HERE, ".."),
}
mock_domoticz.bind(plugin, params)
spec.loader.exec_module(plugin)
mock_domoticz.bind(plugin, params)

seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 15
commands = sys.argv[3:]

plugin.onStart()
start = time.time()
sent = False
while time.time() - start < seconds:
    time.sleep(1)
    plugin.onHeartbeat()
    if not sent and time.time() - start > 8:
        sent = True
        for c in commands:
            devid, unit, cmd, level = c.split("/")
            print("### command", c)
            plugin.onCommand(devid, int(unit), cmd, float(level) if "." in level else int(level), "")
plugin.onStop()

print("\n=== units ===")
for devid in sorted(plugin.Devices):
    for unit in sorted(plugin.Devices[devid].Units):
        u = plugin.Devices[devid].Units[unit]
        print("%-22s %3d %-45s %-16s n=%-4s s=%-20r used=%s %s" % (
            devid, unit, u.Name, u.TypeName, u.nValue, u.sValue, u.Used,
            {k: v for k, v in u.Options.items() if k not in ("LevelActions",)}))
errors = [l for l in mock_domoticz.LOG if l.startswith("Error")]
print("\n%d errors" % len(errors))
for e in errors:
    print(e)
