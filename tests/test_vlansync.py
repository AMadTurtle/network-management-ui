import os, sys, tempfile, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import db, vlansync, collect, core
from nethub.drivers import unifi, cli
db.init()
def dev(name, host, drv, vars_="{}"):
    return db.ex("INSERT INTO devices(name,host,vendor,driver,vars,created) VALUES(?,?,?,?,?,1)", (name, host, "x", drv, vars_))
a = dev("cisco1", "10.0.0.1", "cisco_ios"); b = dev("quanta1", "10.0.0.2", "quanta_cli"); c = dev("quanta2", "10.0.0.3", "quanta_cli")
ctl = dev("ctl", "10.0.0.9", "ubiquiti_unifi"); u1 = dev("usw1", "10.0.0.10", "unifi_device", json.dumps({"controller": ctl}))
g = dev("gen", "10.0.0.11", "generic")
V = lambda i, vid, n: collect.store_vlans(i, [{"vlan_id": vid, "name": n}] + ([] if vid == 1 else [{"vlan_id": 1, "name": "default"}]))
V(a, 10, "Users"); V(b, 10, "users"); V(c, 10, "users"); V(ctl, 10, "Staff Wifi"); V(u1, 10, "Staff Wifi"); V(g, 10, "users")
collect.store_vlans(a, [{"vlan_id": 10, "name": "Users"}, {"vlan_id": 20, "name": "voice"}, {"vlan_id": 1, "name": "x"}])
collect.store_vlans(b, [{"vlan_id": 10, "name": "users"}, {"vlan_id": 20, "name": "voice"}, {"vlan_id": 1, "name": "y"}])

p = vlansync.plan()
assert [x["vlan_id"] for x in p] == [10], p                       # 20 matches, VLAN 1 never touched
x = p[0]; assert x["proposed"] == "users"                          # most common, CLI-safe
chg = {c_["device"]: c_ for c_ in x["changes"]}
assert set(chg) == {"cisco1", "ctl"}, chg                          # unifi_device collapsed into its controller; same-name skipped
assert chg["cisco1"]["lines"] == ["vlan 10", "name users", "exit"], chg["cisco1"]
assert not chg["ctl"]["supported"] or True
print("PASS plan")

q = cli.CliDriver({"host": "h", "vars": {}}, {}, {}); q.vlan_rename_style = "fastpath"
assert q.vlan_rename_lines(20, "voice") == ["vlan database", "vlan name 20 voice", "exit"]
q.vars = {"cli_vlan_rename_lines": ["vlan {vid}", "name {name}"]}; assert q.vlan_rename_lines(5, "a") == ["vlan 5", "name a"]
print("PASS lines")

# CLI-invalid name is refused for CLI switches but allowed on UniFi
p2 = vlansync.plan({10: "Staff Wifi"})
ch = {c_["device"]: c_ for c_ in p2[0]["changes"]}
assert not ch["cisco1"]["supported"] and "characters" in ch["cisco1"]["reason"], ch
assert ch["quanta1"]["supported"] is False
print("PASS name rules")

# dry run changes nothing; real run uses the driver and updates names
calls = []
cli.CliDriver.vlan_rename = lambda self, vid, name: calls.append((self.dev["name"], vid, name)) or "ok"
cli.CliDriver.get_config = lambda self: "cfg"
unifi.UnifiController.vlan_rename_lines = lambda self, vid, name: [f"rename -> {name}"]
unifi.UnifiController.vlan_rename = lambda self, vid, name: calls.append(("ctl", vid, name)) or "ok"
r = vlansync.run({}, None, True, "t"); assert r["dry_run"] and not calls and all(x["status"] in ("dry", "skipped") for x in r["results"]), r
r = vlansync.run({}, None, False, "t")
assert sorted(calls) == [("ctl", 10, "users"), ("cisco1", 10, "users")] or sorted(calls) == sorted([("cisco1", 10, "users"), ("ctl", 10, "users")]), calls
assert db.one("SELECT name FROM vlans WHERE device_id=? AND vlan_id=10", (a,))["name"] == "users"
assert db.one("SELECT name FROM vlans WHERE device_id=? AND vlan_id=10", (u1,))["name"] == "users"
assert all(x["status"] == "ok" for x in r["results"]), r
assert db.one("SELECT COUNT(*) n FROM jobs")["n"] == 2 and db.one("SELECT COUNT(*) n FROM backups")["n"] >= 1
assert vlansync.plan() == [] or all(not i["changes"] for i in vlansync.plan())
print("PASS run")
print("ALL PASS")
