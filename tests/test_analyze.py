import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import cli, db, analyze, collect
from nethub.app import create_app
from nethub.drivers.demo import Demo
db.init()
bad = 0
def ok(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
CFG = """hostname a
no spanning-tree vlan 10,20
spanning-tree mode pvst
no ip igmp snooping
logging console debugging
interface Gi1/0/1
 description uplink
 speed 100
 duplex half
!
interface Gi1/0/2
 description ok
!
interface Gi1/0/3; reload
 speed 10
!
"""
a = db.ex("INSERT INTO devices(name,host,driver) VALUES('a','10.0.0.1','demo')")
b = db.ex("INSERT INTO devices(name,host,driver) VALUES('b','10.0.0.2','aruba_os')")
db.ex("INSERT INTO backups(device_id,ts,sha,content) VALUES(?,?,?,?)", (a, time.time(), "x", CFG))
db.ex("INSERT INTO backups(device_id,ts,sha,content) VALUES(?,?,?,?)", (b, time.time(), "y", CFG))
now = time.time()
def iface(dev, idx, name, speed, inb=0, outb=0, err=0, oper=1):
    db.ex("INSERT INTO interfaces(device_id,ifindex,name,alias,admin,oper,speed_mbps,in_bps,out_bps,err_delta,err_total,in_discards,out_discards,updated) VALUES(?,?,?,?,1,?,?,?,?,?,?,0,0,?)",
          (dev, idx, name, "", oper, speed, inb, outb, err, err, now))
iface(a, 1, "Gi1/0/1", 1000, 950e6, 10e6); iface(a, 2, "Gi1/0/2", 1000, 750e6, 0, err=5); iface(a, 3, "Gi1/0/9", 1000, 1e6, 1e6)
iface(b, 1, "Te1/1", 100)
collect.store_neighbors(a, [{"port": "Gi1/0/9", "proto": "lldp", "name": "b", "remote_port": "Te1/1"}])
r = analyze.analyze()
F = {f["id"]: f for f in r["findings"]}
rules = {(f["device"], f["rule"]) for f in r["findings"]}
ok("stp disabled critical", ("a", "stp_disabled") in rules and F[f"{a}:stp_disabled:10,20"]["severity"] == "critical" and F[f"{a}:stp_disabled:10,20"]["fix"] == ["spanning-tree vlan 10,20"])
ok("config rules found", {("a", "stp_legacy"), ("a", "igmp_off"), ("a", "console_debug"), ("a", "hard_speed_duplex")} <= rules)
ok("hard speed fix lines", F[f"{a}:hard_speed_duplex:Gi1/0/1"]["fix"] == ["interface Gi1/0/1", "no speed", "no duplex", "exit"])
ok("injected interface name ignored", not any("reload" in (f["port"] + str(f["fix"])) for f in r["findings"]))
ok("saturation severity", F[f"{a}:saturated:Gi1/0/1"]["severity"] == "critical" and F[f"{a}:saturated:Gi1/0/2"]["severity"] == "warning")
ok("errors rule", (("a", "errors")) in rules)
sm = [f for f in r["findings"] if f["rule"] == "speed_mismatch"]
ok("speed mismatch via LLDP neighbor", len(sm) == 1 and sm[0]["port"] == "Gi1/0/9" and "100 Mb/s" in sm[0]["detail"])
ok("unknown-syntax platform: advice only", ("b", "stp_legacy") in rules and not F[f"{b}:stp_legacy:"]["fixable"] and F[f"{b}:stp_legacy:"]["fix"] is None)
ok("live findings have no fix", not F[f"{a}:saturated:Gi1/0/1"]["fixable"])
ok("sorted by severity", [f["severity"] for f in r["findings"]][0] == "critical")
app = create_app(); cli.add_user("admin", "correct-horse-battery")
c = app.test_client(); H = {"X-NetHub": "1"}; c.post("/api/login", json={"username": "admin", "password": "correct-horse-battery"})
ok("api", len(c.get("/api/analysis").get_json()["findings"]) == len(r["findings"]) and len(c.get(f"/api/analysis?device_ids={b}").get_json()["findings"]) < len(r["findings"]))
ids = [f"{a}:stp_disabled:10,20", f"{a}:hard_speed_duplex:Gi1/0/1", f"{b}:stp_legacy:", f"{a}:gone:x"]
x = c.post("/api/analysis/fix", json={"ids": ids}, headers=H).get_json()
st = [y["status"] for y in x["results"]]
ok("dry run default; no change", x["dry_run"] and st.count("dry") == 1 and st.count("skipped") == 2 and a not in Demo._cfg and not db.one("SELECT 1 x FROM jobs"))
dry = next(y for y in x["results"] if y["status"] == "dry")
ok("dry preview groups lines", "spanning-tree vlan 10,20" in dry["lines"] and "interface Gi1/0/1" in dry["lines"] and "disruptive" in " ".join(dry["steps"]))
x = c.post("/api/analysis/fix", json={"ids": ids[:2], "dry_run": False}, headers=H).get_json()
ok("real run", x["results"][0]["status"] == "ok" and "config backed up" in x["results"][0]["steps"] and "no speed" in Demo._cfg[a])
ok("job + event + backup", db.one("SELECT 1 x FROM jobs WHERE device_id=?", (a,)) and db.one("SELECT 1 x FROM events WHERE kind='analysis_fix'"))
ok("client cannot send commands", c.post("/api/analysis/fix", json={"ids": [{"lines": ["reload"]}]}, headers=H).status_code == 400 and c.post("/api/analysis/fix", json={}, headers=H).status_code == 400)
ok("needs header", c.post("/api/analysis/fix", json={"ids": ids[:1]}).status_code == 403)
sys.exit(1 if bad else 0)
