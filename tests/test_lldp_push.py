import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import cli, db, drivers
from nethub.drivers import DriverError
from nethub.drivers.vendors_cli import CiscoIOS, ArubaCX, ArubaOS, QuantaCli
from nethub.app import create_app
db.init()
bad = 0
def ok(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
mk = lambda C, v=None: C({"host": "h", "vars": v or {}}, {}, {})
ok("cisco plan", mk(CiscoIOS).lldp_plan(True) == ["lldp run"] and mk(CiscoIOS).lldp_plan(False) == ["no lldp run"])
ok("aos-cx plan", mk(ArubaCX).lldp_plan(True) == ["lldp"] and mk(ArubaCX).lldp_plan(False) == ["no lldp"])
try: mk(QuantaCli).lldp_plan(True); ok("no guess for unknown firmware", False)
except DriverError as e: ok("no guess for unknown firmware", "cli_lldp_lines" in str(e))
try: mk(ArubaOS).lldp_plan(True); ok("aos-switch needs override", False)
except DriverError: ok("aos-switch needs override", True)
ok("override list", mk(QuantaCli, {"cli_lldp_lines": ["lldp transmit"]}).lldp_plan(False) == ["lldp transmit"])
ok("override dict", mk(QuantaCli, {"cli_lldp_lines": {"enable": ["a"], "disable": ["b"]}}).lldp_plan(False) == ["b"])
try: mk(QuantaCli, {"cli_lldp_lines": "x"}).lldp_plan(True); ok("bad override refused", False)
except DriverError: ok("bad override refused", True)
app = create_app(); cli.add_user("admin", "correct-horse-battery")
c = app.test_client(); H = {"X-NetHub": "1"}; c.post("/api/login", json={"username": "admin", "password": "correct-horse-battery"})
a = db.ex("INSERT INTO devices(name,host,driver) VALUES('d1','10.0.0.1','demo')")
b = db.ex("INSERT INTO devices(name,host,driver) VALUES('nolldp1','10.0.0.2','demo')")
g = db.ex("INSERT INTO devices(name,host,driver) VALUES('gen','10.0.0.3','generic')")
r = c.post("/api/lldp/push", json={"device_ids": [a, b, g]}, headers=H).get_json()
st = {x["device"]: x for x in r["results"]}
ok("dry run is default and changes nothing", r["dry_run"] and st["d1"]["status"] == "dry" and st["d1"]["lines"] == "lldp run"
   and not db.one("SELECT 1 x FROM jobs") and not db.one("SELECT 1 x FROM backups"))
ok("unsupported reported per device", st["nolldp1"]["status"] == "failed" and "not supported" in st["nolldp1"]["message"] and st["gen"]["status"] == "skipped")
r = c.post("/api/lldp/push", json={"device_ids": [a], "dry_run": False}, headers=H).get_json()
ok("real run ok", r["results"][0]["status"] == "ok" and "config backed up" in r["results"][0]["steps"])
ok("backup + job + event recorded", db.one("SELECT 1 x FROM backups WHERE device_id=?", (a,)) and db.one("SELECT 1 x FROM jobs WHERE device_id=? AND status='ok'", (a,)) and db.one("SELECT 1 x FROM events WHERE kind='lldp_push'"))
from nethub.drivers.demo import Demo
ok("config actually pushed", "lldp run" in Demo._cfg[a])
ok("disable", c.post("/api/lldp/push", json={"device_ids": [a], "enable": False}, headers=H).get_json()["results"][0]["lines"] == "no lldp run")
ok("validation", c.post("/api/lldp/push", json={"device_ids": []}, headers=H).status_code == 400 and c.post("/api/lldp/push", json={"device_ids": ["x"]}, headers=H).status_code == 400)
ok("needs header", c.post("/api/lldp/push", json={"device_ids": [a]}).status_code == 403)
ok("caps exposed", "lldp_setup" in next(x for x in c.get("/api/devices").get_json()["items"] if x["id"] == a)["caps"])
sys.exit(1 if bad else 0)
