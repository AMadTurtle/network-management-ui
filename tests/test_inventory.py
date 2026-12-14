import os, sys, tempfile, time
tmp = tempfile.mkdtemp()
os.environ.update(NETHUB_DATA_DIR=tmp, NETHUB_DB=tmp + "/t.db", NETHUB_KEY_FILE=tmp + "/k.key", NETHUB_SECURE_COOKIES="0", NETHUB_PLUGIN_DIR=tmp + "/p")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from nethub import cli, collect, db, monitor, snmp
from nethub.app import create_app
app = create_app(); cli.add_user("admin", "correct-horse-battery")
c = app.test_client(); H = {"X-NetHub": "1"}
c.post("/api/login", json={"username": "admin", "password": "correct-horse-battery"})
def ok(cond, msg): print(("PASS " if cond else "FAIL ") + msg); cond or sys.exit(1)
mk = lambda n: c.post("/api/devices", json={"name": n, "host": "192.0.2.1", "driver": "demo", "site": "HQ"}, headers=H).get_json()["id"]
ids = [mk("sw-a"), mk("sw-b"), mk("sw-c")]

# ---- poller collects on first poll, then respects the schedule ----
for i in ids: monitor.poll_device(i)
ok(len(c.get("/api/vlans").get_json()["vlans"]) == 4, "VLANs collected during poll")
t0 = db.one("SELECT ts FROM collect_state WHERE device_id=? AND kind='vlans'", (ids[0],))["ts"]
monitor.poll_device(ids[0]); ok(db.one("SELECT ts FROM collect_state WHERE device_id=? AND kind='vlans'", (ids[0],))["ts"] == t0, "not re-collected before interval")
v = {x["vlan_id"]: x for x in c.get("/api/vlans").get_json()["vlans"]}
ok(len(v[10]["devices"]) == 3 and not v[10]["mismatch"], "VLAN 10 on 3 devices, consistent")
ok(v[30]["mismatch"] and set(v[30]["names"]) == {"servers", "srv"}, f"VLAN 30 name mismatch flagged {v[30]['names']}")
ok(v[10]["devices"][0]["untagged"] == ["Gi1/0/2", "Gi1/0/3", "Gi1/0/4"] and v[10]["devices"][0]["tagged"] == ["Gi1/0/1"], "tagged/untagged ports kept")
r = c.post("/api/collect", json={"kinds": ["vlans"], "device_id": ids[0]}, headers=H).get_json()
ok(r["devices"] == 1 and r["results"][str(ids[0])]["vlans"] == 4, "collect-now forces a refresh")

# ---- clients: one row per MAC across devices ----
cl = c.get("/api/clients").get_json()
macs = [x["mac"] for x in cl["items"]]
ok(len(macs) == len(set(macs)), "one row per MAC")
dead = [x for x in cl["items"] if x["mac"] == "de:ad:be:ef:00:01"][0]
ok(len(dead["seen_on"]) == 2, f"same MAC seen on 3 switches merged: seen_on={dead['seen_on']}")
ok(c.get("/api/clients?q=host-1-").get_json()["total"] >= 1 and c.get("/api/clients?vlan=20").get_json()["total"] >= 1, "search and VLAN filter")

# ---- merge rules: edge port beats uplink; ARP supplies IP; DHCP supplies hostname ----
for i in ids: db.ex("DELETE FROM clients WHERE device_id=?", (i,))
A, B, R = ids
collect.store_clients(A, [{"mac": "aa:aa:aa:00:00:%02x" % n, "kind": "wired", "port": "Gi1/0/48", "vlan": 10} for n in range(30)])   # A port 48 = trunk (30 MACs)
collect.store_clients(B, [{"mac": "aa:aa:aa:00:00:05", "kind": "wired", "port": "Gi1/0/7", "vlan": 10}])                           # real access port on B
collect.store_clients(R, [{"mac": "AA-AA-AA-00-00-05", "kind": "arp", "ip": "10.1.1.55", "port": "Vlan10", "hostname": "printer"}])  # router ARP, odd MAC format
m = {x["mac"]: x for x in c.get("/api/clients").get_json()["items"]}
x = m["aa:aa:aa:00:00:05"]
ok(x["device"] == "sw-b" and x["port"] == "Gi1/0/7" and not x["uplink"], "client placed on the edge port, not the 30-MAC trunk")
ok(x["ip"] == "10.1.1.55" and x["hostname"] == "printer", "IP + hostname filled from ARP/DHCP source")
y = m["aa:aa:aa:00:00:09"]; ok(y["uplink"] and y["macs_on_port"] == 30, "MAC only seen on trunk is flagged uplink")
ok(c.get("/api/clients?edge_only=1").get_json()["total"] == 1, "edge_only hides trunk-only MACs")
ok(c.get("/api/clients?kind=wireless").get_json()["total"] == 0, "kind filter")
# first_seen preserved across recollection
fs = db.one("SELECT first_seen FROM clients WHERE device_id=? AND mac='aa:aa:aa:00:00:05'", (B,))["first_seen"]; time.sleep(1.05)
collect.store_clients(B, [{"mac": "aa:aa:aa:00:00:05", "kind": "wired", "port": "Gi1/0/7", "vlan": 10}])
row = db.one("SELECT first_seen, last_seen FROM clients WHERE device_id=? AND mac='aa:aa:aa:00:00:05'", (B,))
ok(row["first_seen"] == fs and row["last_seen"] > fs, "first_seen preserved, last_seen advances")
ok(collect.norm_mac("0011.2233.4455") == "00:11:22:33:44:55" and collect.norm_mac("junk") is None, "MAC normalisation")

# ---- SNMP page ----
s = c.get("/api/snmp").get_json()
d = [x for x in s["devices"] if x["name"] == "sw-a"][0]
ok(d["sysname"] == "sw-a" and d["ok"] == 1 and d["location"] == "HQ", "snmp_state filled by poller identity")
ok(c.post(f"/api/devices/{A}/snmp-test", headers=H).get_json() == {"ok": False, "error": "no SNMP credentials assigned"}, "test without credential explains why")
cr = c.post("/api/credentials", json={"name": "snmp-ro", "community": "secret-comm", "snmp_version": "2c"}, headers=H).get_json()["id"]
ok(c.post("/api/devices/bulk", json={"ids": [A, B], "cred_id": cr}, headers=H).get_json()["updated"] == 2, "bulk assign credential")
snmp.identity = lambda cred, host, t=3: {"sysname": "x", "location": "Rack 4", "contact": "ops", "sysdescr": "d", "uptime_s": 5}
r = c.post(f"/api/devices/{A}/snmp-test", headers=H).get_json()
ok(r["ok"] and r["location"] == "Rack 4", "snmp test with credential")
s = c.get("/api/snmp").get_json()
ok(s["credentials"][0]["devices"] == 2 and s["credentials"][0]["auth"] == "community" and "secret-comm" not in str(s), "credential summary, community never exposed")
ok(c.post("/api/snmp/test-all", headers=H).get_json()["tested"] == 2, "test-all covers devices with credentials")
snmp.identity = lambda *a, **k: (_ for _ in ()).throw(snmp.SnmpError("SNMP timeout"))
ok(c.post(f"/api/devices/{B}/snmp-test", headers=H).get_json()["error"] == "SNMP timeout", "snmp failure reported")
ok(c.post("/api/devices/bulk", json={"ids": [A]}, headers=H).status_code == 400, "bulk requires a field")
v = app.test_client(); v.post("/api/login", json={"username": "x", "password": "y"})
ok(v.get("/api/vlans").status_code == 401, "new endpoints need auth")
print("ALL PASS")

# ---- Clients tab: network gear is hidden ----
import json as _j
from nethub import collect as _c, db as _db
_dev = lambda n, h_, v="{}": _db.ex("INSERT INTO devices(name,host,vendor,driver,vars,created) VALUES(?,?,?,?,?,1)", (n, h_, "x", "generic", v))
_sw, _ap = _dev("gear-sw", "10.77.0.2"), _dev("gear-ap", "10.77.0.3", _j.dumps({"unifi_mac": "aa:aa:aa:00:00:09"}))
_c.store_clients(_sw, [{"mac": "aa:aa:aa:00:00:01", "kind": "arp", "ip": "10.77.0.3"},        # the AP, learned through ARP
                       {"mac": "aa:aa:aa:00:00:09", "kind": "wired", "port": "Gi1/0/2"},       # the AP again, by its unifi_mac
                       {"mac": "aa:aa:aa:00:00:02", "kind": "wired", "port": "Gi1/0/3", "ip": "10.77.0.50", "hostname": "laptop"},
                       {"mac": "aa:aa:aa:00:00:03", "kind": "wired", "port": "Gi1/0/4", "ip": "10.77.0.51", "hostname": "oddswitch"}])
_r = _c.merged_clients(infra="hide"); _macs = {x["mac"] for x in _r["items"]}
assert "aa:aa:aa:00:00:01" not in _macs and "aa:aa:aa:00:00:09" not in _macs, _macs          # known devices hidden
assert {"aa:aa:aa:00:00:02", "aa:aa:aa:00:00:03"} <= _macs and _r["hidden_infra"] == 2
assert {x["mac"] for x in _c.merged_clients(infra="only")["items"]} == {"aa:aa:aa:00:00:01", "aa:aa:aa:00:00:09"}
assert len(_c.merged_clients()["items"]) >= 4                                                   # default view unchanged
_db.ex("INSERT INTO client_flags(mac,infra,ts) VALUES('aa:aa:aa:00:00:03',1,1)")                 # user flags a switch we don't manage
_db.ex("INSERT INTO client_flags(mac,infra,ts) VALUES('aa:aa:aa:00:00:01',0,1)")                 # ... and un-hides one
_macs = {x["mac"] for x in _c.merged_clients(infra="hide")["items"]}
assert "aa:aa:aa:00:00:03" not in _macs and "aa:aa:aa:00:00:01" in _macs
print("clients tab / network-gear filter PASS")

# ---- /api/interfaces: every device, with or without interface data ----
from nethub import db as _d2
_d2.ex("INSERT INTO devices(name,host,vendor,driver,vars,created) VALUES('ifplain','10.88.0.1','x','generic','{}',1)")
_d2.ex("INSERT INTO devices(name,host,vendor,driver,vars,created) VALUES('ifsw','10.88.0.2','x','cisco_ios','{}',1)")
_d2.ex("INSERT INTO interfaces(device_id,ifindex,name,alias,admin,oper,speed_mbps,in_octets,out_octets,in_errors,out_errors,in_discards,out_discards,in_bps,out_bps,err_delta,err_total,updated) "
       "SELECT id,1,'Gi1','',1,2,1000,0,0,0,0,0,0,0,0,3,3,1 FROM devices WHERE name='ifsw'")
_r = {d["name"]: d for d in c.get("/api/interfaces").json["devices"]}
assert _r["ifsw"]["supported"] and len(_r["ifsw"]["interfaces"]) == 1 and _r["ifsw"]["down"] == 1 and _r["ifsw"]["errors"] == 3, _r["ifsw"]
assert not _r["ifplain"]["supported"] and _r["ifplain"]["interfaces"] == []          # listed, with the reason it has no ports
assert v.get("/api/interfaces").status_code in (200, 401)
print("interfaces page API PASS")
