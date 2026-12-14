import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import snmp, db, collect
from nethub.drivers.unifi import unifi_neighbors
db.init()
bad = 0
def check(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
R, L = snmp.LLDP_REM, snmp.LLDP_LOC
hx = lambda s: " ".join("%02X" % b for b in s.encode())
txt = {f"{R}.4.0.3.1": "macAddress(4)", f"{R}.6.0.3.1": "interfaceName(5)", f"{R}.9.0.3.1": "core-sw1", f"{R}.10.0.3.1": "Cisco IOS",
       f"{R}.8.0.3.1": "Te1/0/1 uplink", f"{R}.9.0.7.1": "ap-lobby", f"{R}.6.0.7.1": "macAddress(3)", f"{R}.4.0.7.1": "macAddress(4)"}
hexed = {f"{R}.5.0.3.1": "00 1A 2B 3C 4D 5E", f"{R}.7.0.3.1": hx("Te1/0/1"), f"{R}.5.0.7.1": "AA BB CC DD EE FF", f"{R}.7.0.7.1": "11 22 33 44 55 66"}
loc = {f"{L}.4.3": "Gi1/0/3", f"{L}.4.7": "Gi1/0/7"}
rows = snmp.parse_lldp(txt, hexed, loc, {3: "Gi1/0/3", 7: "Gi1/0/7"})
check("lldp two neighbours", len(rows) == 2)
a = next(r for r in rows if r["port"] == "Gi1/0/3")
check("name/port/chassis", a["name"] == "core-sw1" and a["remote_port"] == "Te1/0/1 uplink" and a["chassis"] == "00:1a:2b:3c:4d:5e" and a["proto"] == "lldp")
b = next(r for r in rows if r["port"] == "Gi1/0/7")
check("mac port id decoded, no name stays empty-safe", b["remote_port"] == "11:22:33:44:55:66" and b["name"] == "ap-lobby")
rows = snmp.parse_lldp(txt, hexed, {}, {3: "Gi1/0/3"})
check("local port falls back to ifIndex name / portN", {r["port"] for r in rows} == {"Gi1/0/3", "port7"})
C = snmp.CDP
cdp = snmp.parse_cdp({f"{C}.6.3.1": "dist-sw", f"{C}.7.3.1": "Gi0/1", f"{C}.8.3.1": "cisco WS-C3850", f"{C}.4.3.1": "0A 00 00 05"}, {3: "Gi1/0/3"})
check("cdp", cdp == [{"port": "Gi1/0/3", "proto": "cdp", "name": "dist-sw", "remote_port": "Gi0/1", "descr": "cisco WS-C3850", "chassis": "10.0.0.5"}])
u = unifi_neighbors({"port_table": [{"port_idx": 5, "name": "Uplink"}], "lldp_table": [
    {"local_port_idx": 5, "chassis_id": "aa:bb:cc:00:00:01", "chassis_name": "gw", "port_id": "eth2"}, {"local_port_name": "eth9", "chassis_id": "x"}, "junk"]})
check("unifi lldp_table", len(u) == 2 and u[0]["port"] == "Uplink" and u[0]["name"] == "gw" and u[0]["remote_port"] == "eth2" and u[1]["port"] == "eth9" and u[1]["name"] == "x")
did = db.ex("INSERT INTO devices(name,host,driver) VALUES('s1','10.0.0.1','demo')")
check("store", collect.store_neighbors(did, rows) == 2)
check("by port", collect.neighbors_by_port(did)[did]["Gi1/0/3"][0]["name"] == "core-sw1")
collect.store_neighbors(did, rows[:1])
check("replace", sum(len(v) for v in collect.neighbors_by_port(did)[did].values()) == 1)
# end-to-end with the demo driver: collect -> /api/interfaces + per-device endpoint
from nethub.app import create_app
from nethub import cli
from nethub import core, monitor
app = create_app(); cli.add_user("admin", "correct-horse-battery")
c = app.test_client(); c.post("/api/login", json={"username": "admin", "password": "correct-horse-battery"})
dev = core.load_device(did)
rep = collect.collect(dev, core.make_driver(dev), ["neighbors"], force=True)
check("collect neighbors via driver", rep.get("neighbors") == 2)
for r in db.q("SELECT 1"): pass
db.ex("INSERT INTO interfaces(device_id,ifindex,name,alias,admin,oper,speed_mbps,updated) VALUES(?,?,?,?,?,?,?,?)", (did, 1, "Gi1/0/1", "", 1, 1, 1000, time.time()))
j = c.get("/api/interfaces").get_json()["devices"]
ifs = next(x for x in j if x["id"] == did)["interfaces"]
check("/api/interfaces carries neighbors", ifs[0]["neighbors"] and ifs[0]["neighbors"][0]["name"].startswith("core-sw"))
check("device interfaces endpoint", c.get(f"/api/devices/{did}/interfaces").get_json()[0]["neighbors"][0]["port"])
sys.exit(1 if bad else 0)
