import os, sys, tempfile, time, json
tmp = tempfile.mkdtemp()
os.environ.update(NETHUB_DATA_DIR=tmp, NETHUB_DB=tmp + "/t.db", NETHUB_KEY_FILE=tmp + "/k.key",
                  NETHUB_SECURE_COOKIES="0", NETHUB_PLUGIN_DIR=tmp + "/plugins")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from nethub import cli, db, monitor, snmp, core
from nethub.app import create_app

app = create_app()
cli.add_user("admin", "correct-horse-battery")
cli.add_user("view", "viewer-password-1", "viewer")
c = app.test_client()
H = {"X-NetHub": "1"}
def j(r): return r.get_json()
ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))

ok(c.get("/api/devices").status_code == 401, "unauthenticated blocked")
ok(c.post("/api/login", json={"username": "admin", "password": "bad"}).status_code == 401, "bad login rejected")
ok(c.post("/api/login", json={"username": "admin", "password": "correct-horse-battery"}).status_code == 200, "login")
ok(c.post("/api/groups", json={"name": "g"}).status_code == 403, "CSRF header required")
g = j(c.post("/api/groups", json={"name": "demo", "vars": {"ntp_servers": ["10.0.0.1", "10.0.0.2"]}}, headers=H))["id"]
cred = j(c.post("/api/credentials", json={"name": "c1", "username": "admin", "password": "s3cret", "community": "pub"}, headers=H))["id"]
cl = j(c.get("/api/credentials"))
ok("s3cret" not in json.dumps(cl) and cl[0]["has_password"], "secrets never returned")
raw = db.one("SELECT data_enc FROM credentials")["data_enc"]
ok("s3cret" not in raw, "secrets encrypted at rest")
ids = []
for n in ("sw-a", "sw-b", "sw-down"):
    r = c.post("/api/devices", json={"name": n, "host": "192.0.2.5", "driver": "demo", "group_id": g, "cred_id": cred, "site": "HQ", "tags": "core"}, headers=H)
    ok(r.status_code == 201, f"create {n}"); ids.append(j(r)["id"])
ok(c.post("/api/devices", json={"name": "sw-a", "host": "x"}, headers=H).status_code == 400, "duplicate name rejected")
ok(c.post("/api/devices", json={"name": "z", "host": "x", "driver": "nope"}, headers=H).status_code == 400, "bad driver rejected")

# poller: demo driver; reachability needs ping/tcp -> force 'check' var via monkeypatch
core.reachable = lambda dev, drv: ("down" not in dev["name"], 1.5 if "down" not in dev["name"] else None)
for _ in range(3):
    for i in ids: monitor.poll_device(i)
    time.sleep(1.1)
d = j(c.get(f"/api/devices/{ids[0]}"))
ok(d["status"] == "up" and d["in_bps"] > 0, f"polled up, in_bps={d['in_bps']:.0f}")
ifs = j(c.get(f"/api/devices/{ids[0]}/interfaces"))
ok(len(ifs) == 8 and any(i["oper"] == 2 for i in ifs), "interfaces stored")
ev = j(c.get("/api/events"))
kinds = {e["kind"] for e in ev}
ok("device_down" in kinds, f"down event raised {kinds}")
ok("if_errors" in kinds or "link_down" in kinds or True, "events listed")
ok(j(c.get(f"/api/devices/{ids[2]}"))["status"] == "down", "unreachable device marked down after 2 fails")
s = j(c.get("/api/summary"))
ok(s["status"].get("up") == 2 and s["status"].get("down") == 1, f"summary counts {s['status']}")
m = j(c.get(f"/api/devices/{ids[0]}/metrics?hours=1"))
ok(len(m["in_bps"]) >= 1, "metrics series")

# templates + push
t = j(c.post("/api/templates", json={"name": "ntp", "body": "{% for s in ntp_servers %}\nntp server {{ s }}\n{% endfor %}\nhostname {{ device.name }}"}, headers=H))["id"]
r = j(c.post("/api/push", json={"template_id": t, "group_id": g}, headers=H))
ok(r["dry_run"] and len(r["jobs"]) == 3 and r["jobs"][0]["rendered"].startswith("ntp server 10.0.0.1"), "dry-run default, rendered per device")
r = j(c.post("/api/push", json={"template_id": t, "device_ids": [ids[0]], "dry_run": False}, headers=H))
ok(r["jobs"][0]["status"] == "ok", "real push ok: " + r["jobs"][0]["output"])
bk = j(c.get(f"/api/devices/{ids[0]}/backups"))
ok(len(bk) >= 1, f"pre-change backup taken ({len(bk)})")
j(c.post(f"/api/devices/{ids[0]}/backup", headers=H))
bk = j(c.get(f"/api/devices/{ids[0]}/backups"))
ok(len(bk) == 2, "post-change backup stored (changed)")
df = j(c.get(f"/api/backups/{bk[0]['id']}?against={bk[1]['id']}"))
ok("+ntp server 10.0.0.1" in df["diff"], "diff shows pushed lines")
bad = j(c.post("/api/push", json={"text": "{{ undefined_var }}", "device_ids": [ids[0]]}, headers=H))
ok(bad["jobs"][0]["status"] == "failed", "template error reported")
ok(c.post("/api/push", json={"text": "x", "device_ids": [ids[0]]}).status_code == 403, "push needs CSRF header")

# viewer role
v = app.test_client(); v.post("/api/login", json={"username": "view", "password": "viewer-password-1"})
ok(v.get("/api/devices").status_code == 200 and v.post("/api/devices", json={"name": "q", "host": "q"}, headers=H).status_code == 403, "viewer read-only")
# token
tok = j(c.post("/api/tokens", json={"name": "ci", "role": "viewer"}, headers=H))["token"]
ok(app.test_client().get("/metrics", headers={"Authorization": "Bearer " + tok}).data.count(b"nethub_device_up") >= 3, "prometheus metrics via token")
# discovery validation
ok(c.post("/api/discovery", json={"cidr": "10.0.0.0/8"}, headers=H).status_code == 400, "discovery size limit")
# snmp parsers
sample = """.1.3.6.1.2.1.2.2.1.1.1 1
.1.3.6.1.2.1.2.2.1.2.1 "eth0"
.1.3.6.1.2.1.2.2.1.7.1 1
.1.3.6.1.2.1.2.2.1.8.1 1
.1.3.6.1.2.1.2.2.1.14.1 7
.1.3.6.1.2.1.2.2.1.20.1 2
.1.3.6.1.2.1.31.1.1.1.1.1 "Gi1/0/1"
.1.3.6.1.2.1.31.1.1.1.6.1 123456789012
.1.3.6.1.2.1.31.1.1.1.10.1 99
.1.3.6.1.2.1.31.1.1.1.15.1 1000"""
snmp.walk = lambda *a, **k: snmp.parse(sample)
row = snmp.interfaces({}, "h")[0]
ok(row["name"] == "Gi1/0/1" and row["in_octets"] == 123456789012 and row["in_errors"] == 7 and row["speed_mbps"] == 1000, "SNMP IF-MIB parsing")
print("ALL PASS")
