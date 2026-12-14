import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import snmp
from nethub.drivers import apc as A, get
assert get("apc") is A.Apc
bad = 0
def check(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
O = A.OID
good = {O["model"]: "Smart-UPS 1500", O["firmware"]: "UPS 09.3", O["serial"]: "AS123", O["battery_status"]: "2", O["capacity"]: "100", O["temp"]: "27",
        O["runtime"]: "270000", O["replace"]: "1", O["output_status"]: "2", O["load"]: "23", O["in_voltage"]: "230", O["out_voltage"]: "230"}
s = A.parse_status(good)
check("parse", s["model"] == "Smart-UPS 1500" and s["runtime_min"] == 45 and s["capacity"] == 100 and s["load"] == 23 and s["output"] == 2)
check("summary", A.summary(s) == "APC Smart-UPS 1500 · on line · battery 100% · runtime 45 min · load 23%")
check("healthy: every check ok", all(ok for _, ok, _ in A.evaluate(s)))
b = A.parse_status(dict(good, **{O["output_status"]: "3", O["runtime"]: "30000", O["battery_status"]: "3", O["replace"]: "2", O["capacity"]: "40", O["load"]: "95"}))
res = {k: ok for k, ok, _ in A.evaluate(b)}
check("problems flagged", res == {"apc-battery-power": False, "apc-output-off": True, "apc-bypass": True, "apc-battery-low": False, "apc-replace-battery": False, "apc-runtime": False, "apc-capacity": False, "apc-load": False})
check("on battery message shows runtime", "5 min left" in [m for k, ok, m in A.evaluate(b) if k == "apc-battery-power"][0])
check("thresholds configurable", all(ok for _, ok, _ in A.evaluate(s, load_warn=90)) and not dict((k, ok) for k, ok, _ in A.evaluate(s, load_warn=20))["apc-load"])
check("bypass + off", not dict((k, ok) for k, ok, _ in A.evaluate(A.parse_status(dict(good, **{O["output_status"]: "9"}))))["apc-bypass"] and not dict((k, ok) for k, ok, _ in A.evaluate(A.parse_status(dict(good, **{O["output_status"]: "7"}))))["apc-output-off"])
check("PDU without UPS objects: nothing evaluated", A.evaluate(A.parse_status({})) == [])
calls = []
def fake_get(cred, host, oids, timeout=3):
    calls.append(oids); return dict(good)
snmp.get = fake_get
dev = lambda cred, v=None: A.Apc({"host": "ups", "vars": v or {}}, cred, {})
orig = snmp.identity
snmp.identity = lambda cred, host, t=3: {"sysdescr": "APC Web/SNMP Management Card", "uptime_s": 5, "sysname": "ups1"}
i = dev({"community": "c"}).identify()
check("identify uses UPS summary + firmware", i["sysdescr"].startswith("APC Smart-UPS 1500") and i["firmware"] == "UPS 09.3" and i["uptime_s"] == 5 and i["model"] == "Smart-UPS 1500")
check("extra_checks via snmp, vars override", len(dev({"community": "c"}).extra_checks()) >= 7 and not dict((k, ok) for k, ok, _ in dev({"community": "c"}, {"apc_load_warn": "10"}).extra_checks())["apc-load"])
check("no credential: no checks, clear error", dev({}).extra_checks() == [] and not dev({}).caps() - {"snmp", "interfaces"})
try: dev({})._status(); check("error", False)
except A.DriverError as e: check("error", "SNMP credential" in str(e))
check("detection", A.Apc.matches("APC Web/SNMP Management Card (MB:v4.1.0 PF:v6.5.0)") and A.Apc.matches("", "1.3.6.1.4.1.318.1.3.2.8"))
print("ALL PASS" if not bad else f"{bad} FAILED"); sys.exit(bool(bad))
