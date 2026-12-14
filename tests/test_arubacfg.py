import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import cli, db, arubacfg as A
from nethub.app import create_app
db.init()
bad = 0
def ok(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
def lines(dial, key, **p):
    return A.OPS[key]["build"][dial](A.clean(key, p))
ok("os vlan create", lines("os", "vlan_create", vlan="20", name="Servers") == ["vlan 20", 'name "Servers"', "exit"])
ok("cx vlan create", lines("cx", "vlan_create", vlan="20", name="Servers") == ["vlan 20", "name Servers", "exit"])
ok("cx access port blocks per item", lines("cx", "vlan_untagged", ports="1/1/1, 1/1/3-1/1/4", vlan="30") ==
   ["interface 1/1/1", "no routing", "vlan access 30", "exit", "interface 1/1/3-1/1/4", "no routing", "vlan access 30", "exit"])
ok("os tagged", lines("os", "vlan_tagged", ports="A1", vlan="5") == ["vlan 5", "tagged A1", "exit"])
ok("cx lag", lines("cx", "lag", id="3", ports="1/1/5,1/1/6")[:2] == ["interface lag 3", "no shutdown"] and "lag 3" in lines("cx", "lag", id="3", ports="1/1/5")[-3:-1][0])
ok("os lag", lines("os", "lag", id="2", ports="1/1,1/2") == ["trunk 1/1,1/2 trk2 lacp"])
ok("svi / route / gateway", lines("cx", "svi", vlan="10", addr="10.0.10.1/24")[:2] == ["interface vlan 10", "ip address 10.0.10.1/24"]
   and lines("os", "route", net="10.9.0.0/16", gw="10.0.0.1", mode="remove") == ["no ip route 10.9.0.0/16 10.0.0.1"] and lines("cx", "gateway", gw="10.0.0.1") == ["ip route 0.0.0.0/0 10.0.0.1"])
ok("cx-only / os-only ops", "os" not in A.OPS["vlan_native"]["build"] and "cx" not in A.OPS["port_poe"]["build"])
for key, p in [("vlan_create", {"vlan": "20", "name": 'a"b'}), ("vlan_create", {"vlan": "0", "name": "x"}), ("vlan_create", {"vlan": "5000", "name": "x"}), ("vlan_create", {"vlan": "x", "name": "x"}),
               ("port_desc", {"ports": "1/1", "text": "uplink; reload"}), ("port_desc", {"ports": "1/1", "text": "a\nb"}), ("port_state", {"ports": "1/1", "state": "explode"}),
               ("vlan_untagged", {"ports": "1/1;x", "vlan": "5"}), ("vlan_untagged", {"ports": "", "vlan": "5"}), ("svi", {"vlan": "5", "addr": "10.0.0.300/24"}),
               ("route", {"net": "10.0.0.1/8", "gw": "1.1.1.1", "mode": "add"}), ("ntp", {"server": "a b", "mode": "add"}), ("hostname", {"name": "9bad"}),
               ("vlan_delete", {"vlan": "1"}), ("lag", {"id": "999", "ports": "1/1"})]:
    try: A.clean(key, p); ok(f"rejects {key} {p}", False)
    except ValueError: ok(f"rejects {key} {str(p)[:40]}", True)
app = create_app(); cli.add_user("admin", "correct-horse-battery"); cli.add_user("v", "viewer-long-password", "viewer")
c = app.test_client(); H = {"X-NetHub": "1"}; c.post("/api/login", json={"username": "admin", "password": "correct-horse-battery"})
i = db.ex("INSERT INTO devices(name,host,driver) VALUES('arubademo','10.0.0.1','demo')")
r = c.get(f"/api/devices/{i}/aruba").get_json()
ok("describe groups", r["supported"] and {g["name"] for g in r["groups"]} >= {"System", "VLANs", "Ports", "Layer 2", "Layer 3"})
r = c.post(f"/api/devices/{i}/aruba/vlan_create", json={"params": {"vlan": "40", "name": "Cams"}}, headers=H).get_json()
ok("dry run default, nothing recorded", r["dry_run"] and r["results"][0]["status"] == "dry" and "vlan 40" in r["results"][0]["lines"] and not db.one("SELECT 1 x FROM jobs WHERE device_id=?", (i,)))
r = c.post(f"/api/devices/{i}/aruba/port_state", json={"params": {"ports": "1/1/1", "state": "disable"}}, headers=H).get_json()
ok("risky ops warn in dry run", "cut your own connection" in r["results"][0]["message"])
r = c.post(f"/api/devices/{i}/aruba/vlan_create", json={"params": {"vlan": "40", "name": "Cams"}, "dry_run": False}, headers=H).get_json()
ok("real run: backup, job, event", r["results"][0]["status"] == "ok" and "config backed up" in r["results"][0]["steps"] and db.one("SELECT 1 x FROM jobs WHERE device_id=? AND status='ok'", (i,)) and db.one("SELECT 1 x FROM events WHERE kind='feature'"))
r = c.post(f"/api/devices/{i}/aruba/vlan_create", json={"params": {"vlan": "40", "name": "bad name"}, "dry_run": False}, headers=H).get_json()
ok("invalid input never reaches the device", r["results"][0]["status"] == "failed" and db.one("SELECT COUNT(*) n FROM jobs WHERE device_id=?", (i,))["n"] == 1)
ok("unknown op 404", c.post(f"/api/devices/{i}/aruba/reload", json={}, headers=H).status_code == 404)
j = db.ex("INSERT INTO devices(name,host,driver) VALUES('plain','10.0.0.2','linux_shell')")
ok("non-Aruba device: unsupported", c.get(f"/api/devices/{j}/aruba").get_json()["supported"] is False)
v = app.test_client(); v.post("/api/login", json={"username": "v", "password": "viewer-long-password"})
ok("viewer cannot apply", v.post(f"/api/devices/{i}/aruba/hostname", json={"params": {"name": "x"}, "dry_run": False}, headers=H).status_code == 403)
sys.exit(1 if bad else 0)
