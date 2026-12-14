import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import cli, db, features
from nethub.drivers import DriverError
from nethub.drivers.vendors_cli import CiscoIOS, QuantaCli
from nethub.app import create_app
db.init()
bad = 0
def ok(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
mk = lambda C, v=None: C({"host": "h", "vars": v or {}}, {}, {})
ok("cisco builtin", mk(CiscoIOS).feature_lines("ntp", "10.0.0.1") == ["ntp server 10.0.0.1"] and mk(CiscoIOS).feature_lines("syslog", "h.x", "remove") == ["no logging host h.x"])
ok("support states", mk(CiscoIOS).feature_support("ntp") == "builtin" and mk(QuantaCli).feature_support("ntp") == "none"
   and mk(QuantaCli, {"cli_feature_lines": {"ntp": ["sntp server {value}"]}}).feature_support("ntp") == "override")
try: mk(QuantaCli).feature_lines("ntp", "1.1.1.1"); ok("no guessing for unknown platform", False)
except DriverError as e: ok("no guessing for unknown platform", "cli_feature_lines" in str(e))
ok("override used", mk(QuantaCli, {"cli_feature_lines": {"ntp": ["sntp server {value}"]}}).feature_lines("ntp", "1.1.1.1") == ["sntp server 1.1.1.1"])
try: mk(QuantaCli, {"cli_feature_lines": {"ntp": "x"}}).feature_lines("ntp", "1.1.1.1"); ok("bad override refused", False)
except DriverError: ok("bad override refused", True)
for bad_v in ["a b", "x;reboot", "a\nb", "", "x" * 300, 'a"b', "$(id)"]:
    try: features.clean("ntp", {"value": bad_v}); ok(f"rejects {bad_v[:12]!r}", False)
    except ValueError: ok(f"rejects {bad_v[:12]!r}", True)
try: features.clean("hostname", {"value": "sw1", "mode": "remove"}); ok("hostname cannot be removed", False)
except ValueError: ok("hostname cannot be removed", True)
app = create_app(); cli.add_user("admin", "correct-horse-battery"); cli.add_user("v", "viewer-long-password", "viewer")
c = app.test_client(); H = {"X-NetHub": "1"}; c.post("/api/login", json={"username": "admin", "password": "correct-horse-battery"})
i = db.ex("INSERT INTO devices(name,host,driver) VALUES('d1','10.0.0.1','demo')")
r = c.get(f"/api/devices/{i}/features").get_json()
ok("describe", {f["key"] for f in r["forms"]} == {"hostname", "ntp", "syslog"} and any(w["key"] == "lldp" and w["supported"] for w in r["wizards"]))
r = c.post(f"/api/devices/{i}/features/ntp", json={"value": "10.9.9.9"}, headers=H).get_json()
ok("dry run is default and changes nothing", r["dry_run"] and r["results"][0]["status"] == "dry" and "ntp server 10.9.9.9" in r["results"][0]["lines"]
   and not db.one("SELECT 1 x FROM jobs WHERE device_id=?", (i,)))
r = c.post(f"/api/devices/{i}/features/ntp", json={"value": "10.9.9.9", "dry_run": False}, headers=H).get_json()
j = db.one("SELECT * FROM jobs WHERE device_id=?", (i,))
ok("real run: applied, job + event, backup step", r["results"][0]["status"] == "ok" and j and j["status"] == "ok" and "config backed up" in r["results"][0]["steps"]
   and db.one("SELECT 1 x FROM events WHERE kind='feature'"))
r = c.post(f"/api/devices/{i}/features/ntp", json={"value": "bad value", "dry_run": False}, headers=H).get_json()
ok("invalid value refused, nothing pushed", r["results"][0]["status"] == "failed")
ok("unknown feature 404", c.post(f"/api/devices/{i}/features/reboot", json={"value": "x"}, headers=H).status_code == 404)
v = app.test_client(); v.post("/api/login", json={"username": "v", "password": "viewer-long-password"})
ok("viewer cannot apply", v.post(f"/api/devices/{i}/features/ntp", json={"value": "1.1.1.1", "dry_run": False}, headers=H).status_code == 403)
sys.exit(1 if bad else 0)
