import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import cli, collect, db
from nethub.drivers import proxmox as P
from nethub.app import create_app
db.init()
bad = 0
def check(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
res = [{"type": "qemu", "vmid": 100, "name": "web", "node": "pve1", "status": "running", "maxcpu": 4, "cpu": 0.123, "mem": 2147483648, "maxmem": 4294967296, "maxdisk": 34359738368, "uptime": 3600, "tags": "prod;web"},
       {"type": "lxc", "vmid": 101, "name": "dns", "node": "pve2", "status": "stopped", "maxcpu": 1},
       {"type": "qemu", "vmid": 900, "name": "tmpl", "node": "pve1", "status": "stopped", "template": 1},
       {"type": "storage", "id": "storage/pve1/local"}, {"type": "qemu", "vmid": "x"}]
cfg = {("pve1", "qemu", 100): {"net0": "virtio=BC:24:11:AA:BB:CC,bridge=vmbr0,tag=20", "net1": "e1000=BC:24:11:AA:BB:CD,bridge=vmbr1"}, ("pve2", "lxc", 101): {"net0": "name=eth0,bridge=vmbr0,hwaddr=BC:24:11:00:00:01,ip=10.0.0.53/24"}}
g = P.build_guests(res, cfg)
check("only vm/ct, sorted by node/id", [(x["node"], x["vmid"]) for x in g] == [("pve1", 100), ("pve1", 900), ("pve2", 101)])
w = g[0]
check("fields", w["type"] == "qemu" and w["cpus"] == 4 and w["cpu_pct"] == 12.3 and w["maxmem"] == 4294967296 and w["uptime_s"] == 3600 and w["tags"] == "prod;web")
check("nics", [(n["nic"], n["bridge"], n["vlan"]) for n in w["nics"]] == [("net0", "vmbr0", 20), ("net1", "vmbr1", None)] and g[2]["nics"][0]["ip"] == "10.0.0.53")
check("template status", g[1]["status"] == "template")
class Resp:
    def __init__(s, c, d=None): s.status_code, s._d = c, d
    def json(s): return {"data": s._d}
seen = []
def fake(url, headers=None, timeout=None, verify=None):
    p = url.split("/api2/json")[1]; seen.append(p)
    T = {"/cluster/resources?type=vm": res, "/nodes/pve1/qemu/100/config": cfg[("pve1", "qemu", 100)], "/nodes/pve2/lxc/101/config": cfg[("pve2", "lxc", 101)]}
    return Resp(200, T[p]) if p in T else Resp(500)
P.requests.get = fake
drv = P.Proxmox({"host": "h", "vars": {}}, {"username": "root@pam!t", "password": "s"}, {})
gg = drv.guests()
check("driver: one list call + config per guest (failures tolerated)", len(gg) == 3 and seen[0] == "/cluster/resources?type=vm" and "/nodes/pve1/qemu/900/config" in seen and gg[0]["nics"])
check("capability", "guests" in P.Proxmox.capabilities)
app = create_app(); cli.add_user("admin", "correct-horse-battery")
c = app.test_client(); c.post("/api/login", json={"username": "admin", "password": "correct-horse-battery"})
a = db.ex("INSERT INTO devices(name,host,driver) VALUES('pve1','10.0.0.1','proxmox')")
b = db.ex("INSERT INTO devices(name,host,driver) VALUES('sw','10.0.0.2','demo')")
check("store", collect.store_guests(a, gg) == 3)
j = c.get("/api/guests").get_json()
check("api all", len(j["guests"]) == 3 and j["running"] == 1 and j["guests"][0]["device"] == "pve1" and j["guests"][0]["nics"][0]["nic"] == "net0" and [h["name"] for h in j["hosts"]] == ["pve1"])
check("api per device", len(c.get(f"/api/devices/{a}/guests").get_json()) == 3 and c.get(f"/api/devices/{b}/guests").get_json() == [])
collect.store_guests(a, gg[:1])
check("replace on refresh", len(c.get("/api/guests").get_json()["guests"]) == 1)
check("caps exposed to UI", "guests" in next(x for x in c.get("/api/devices").get_json()["items"] if x["id"] == a)["caps"])
sys.exit(1 if bad else 0)
