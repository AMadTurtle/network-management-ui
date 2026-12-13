import json, os, sys, tempfile, time
tmp = tempfile.mkdtemp()
os.environ.update(NETHUB_DATA_DIR=tmp, NETHUB_DB=tmp + "/t.db", NETHUB_KEY_FILE=tmp + "/k.key", NETHUB_SECURE_COOKIES="0", NETHUB_PLUGIN_DIR=tmp + "/p")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from nethub import adopt, cli, crypto, db, snmp
from nethub.app import create_app
from nethub.drivers.demo import Demo
app = create_app(); cli.add_user("admin", "correct-horse-battery"); cli.add_user("view", "viewer-password-1", "viewer")
c = app.test_client(); H = {"X-NetHub": "1"}
c.post("/api/login", json={"username": "admin", "password": "correct-horse-battery"})
def ok(cond, msg): print(("PASS " if cond else "FAIL ") + msg); cond or sys.exit(1)
j = lambda r: r.get_json()
ssh = j(c.post("/api/credentials", json={"name": "ssh-login", "username": "admin", "password": "sw-pass"}, headers=H))["id"]
mk = lambda n, drv="demo": j(c.post("/api/devices", json={"name": n, "host": "192.0.2.1", "driver": drv}, headers=H))["id"]
d1, d2, dg = mk("sw1"), mk("sw2"), mk("plain", "generic")
adopt.time.sleep = lambda s: None
snmp.identity = lambda cred, host, t=3: (_ for _ in ()).throw(snmp.SnmpError("SNMP timeout")) if cred.get("community") not in Demo.snmp_on.values() and cred.get("snmp_user") not in Demo.snmp_on.values() \
    else {"sysname": "sw", "location": "HQ rack", "contact": "ops", "sysdescr": "demo", "uptime_s": 1}
post = lambda **b: c.post("/api/adopt", json=b, headers=H)

# ---- input validation: values end up inside device CLI commands ----
for bad in ({"community": "pub\nreload"}, {"community": 'a"b;c'}, {"community": "ab"}, {"location": "x'; reboot #"}, {"contact": "a`id`"},
            {"version": "3", "snmp_user": "u", "snmp_auth_pass": "short"}, {"version": "3", "snmp_user": "bad user", "snmp_auth_pass": "longenough1"}):
    ok(post(device_ids=[d1], ssh_cred_id=ssh, **bad).status_code == 400, f"rejected {list(bad.values())[0]!r}")
ok(post(ssh_cred_id=ssh).status_code == 400, "needs targets")
ok(post(device_ids=[d1], ssh_cred_id=999).status_code == 400, "unknown credential rejected")

# ---- dry run changes nothing and never shows the secret ----
r = j(post(device_ids=[d1], ssh_cred_id=ssh, community="Sup3rSecret", location="HQ rack 4"))
x = r["results"][0]
ok(r["dry_run"] and x["status"] == "dry" and "Sup3rSecret" not in json.dumps(r) and "********" in x["lines"], "dry run is the default, secret masked in the preview")
ok(db.one("SELECT COUNT(*) n FROM credentials")["n"] == 1 and not Demo.snmp_on and db.one("SELECT cred_id FROM devices WHERE id=?", (d1,))["cred_id"] is None
   and db.one("SELECT COUNT(*) n FROM jobs")["n"] == 0, "dry run touched nothing (no credential, no device change, no job)")

# ---- real run with a generated community ----
r = j(post(device_ids=[d1], ssh_cred_id=ssh, dry_run=False, location="HQ rack 4", contact="netops"))
x = r["results"][0]; gen = r["generated_community"]
ok(x["status"] == "ok" and len(gen) == 16, f"adopted, community generated: {x['steps']}")
cid = db.one("SELECT cred_id FROM devices WHERE id=?", (d1,))["cred_id"]
data = crypto.dec(db.one("SELECT data_enc FROM credentials WHERE id=?", (cid,))["data_enc"])
ok(data["community"] == gen and data["username"] == "admin" and data["password"] == "sw-pass" and data["snmp_version"] == "2c", "new credential = SSH login + SNMP community")
ok(Demo.snmp_on[d1] == gen, "driver applied the change")
ok(db.one("SELECT COUNT(*) n FROM backups WHERE device_id=?", (d1,))["n"] == 1, "config backed up before the change")
ok(db.one("SELECT ok, sysname FROM snmp_state WHERE device_id=?", (d1,)) == {"ok": 1, "sysname": "sw"}, "SNMP state recorded after verification")
ok(any(e["kind"] == "snmp_enabled" for e in db.q("SELECT kind FROM events")), "event logged")
job = db.one("SELECT * FROM jobs"); ok(job and gen not in json.dumps(job) and "********" in job["rendered"], "job log has no secret")
ok(gen not in json.dumps(j(c.get("/api/credentials"))) and gen not in json.dumps(j(c.get("/api/snmp"))), "secret never returned by the API")

# ---- one credential shared across a batch; explicit community; v3 ----
n0 = db.one("SELECT COUNT(*) n FROM credentials")["n"]
r = j(post(device_ids=[d2], ssh_cred_id=ssh, community="Explicit_Comm1", dry_run=False, new_cred_name="shared-snmp"))
ok(r["results"][0]["status"] == "ok" and "generated_community" not in r, "explicit community is not echoed back")
ok(db.one("SELECT name FROM credentials WHERE id=?", (r["credential_id"],))["name"] == "shared-snmp", "custom credential name")
d3, d4 = mk("sw3"), mk("sw4")
r = j(post(device_ids=[d3, d4], ssh_cred_id=ssh, dry_run=False, version="3", snmp_user="nethub", snmp_auth_pass="authpass123", snmp_priv_pass="privpass123"))
ok([x["status"] for x in r["results"]] == ["ok", "ok"] and db.one("SELECT COUNT(*) n FROM credentials")["n"] == n0 + 2, "two devices share ONE new v3 credential")
v3 = crypto.dec(db.one("SELECT data_enc FROM credentials WHERE id=?", (r["credential_id"],))["data_enc"])
ok(v3["snmp_version"] == "3" and v3["snmp_user"] == "nethub" and v3["snmp_priv_pass"] == "privpass123" and "community" not in v3, "v3 credential fields")

# ---- failure modes ----
d5 = mk("sw5"); before = db.one("SELECT COUNT(*) n FROM credentials")["n"]
orig = snmp.identity; snmp.identity = lambda *a, **k: (_ for _ in ()).throw(snmp.SnmpError("SNMP timeout"))
r = j(post(device_ids=[d5], ssh_cred_id=ssh, dry_run=False)); x = r["results"][0]
ok(x["status"] == "unverified" and "UDP 161" in x["message"], "configured-but-silent device is reported as unverified")
ok(db.one("SELECT COUNT(*) n FROM credentials")["n"] == before and db.one("SELECT cred_id FROM devices WHERE id=?", (d5,))["cred_id"] is None, "nothing saved or assigned when verification fails")
snmp.identity = orig
x = j(post(device_ids=[dg], ssh_cred_id=ssh, dry_run=False))["results"][0]
ok(x["status"] == "failed" and "not supported" in x["message"], "platform without SNMP setup explains itself")
x = j(post(device_ids=[mk("nologin")], dry_run=False))["results"][0]
ok(x["status"] == "failed" and "no SSH login" in x["message"], "missing SSH login explained")

# ---- discovery hosts: created only on a real run, reused afterwards ----
ok(j(post(hosts=[{"host": "10.9.9.9", "name": "new-sw", "driver": "demo"}], ssh_cred_id=ssh))["results"][0]["status"] == "dry"
   and not db.one("SELECT 1 x FROM devices WHERE host='10.9.9.9'"), "dry run does not create the discovered device")
r = j(post(hosts=[{"host": "10.9.9.9", "name": "new-sw", "driver": "demo"}], ssh_cred_id=ssh, dry_run=False, community="Disc0very"))
dev = db.one("SELECT * FROM devices WHERE host='10.9.9.9'")
ok(r["results"][0]["status"] == "ok" and dev and dev["driver"] == "demo" and dev["cred_id"] and dev["name"] == "new-sw", "discovered host created + adopted")
j(post(hosts=[{"host": "10.9.9.9", "driver": "demo"}], ssh_cred_id=ssh, dry_run=False, community="Disc0very"))
ok(db.one("SELECT COUNT(*) n FROM devices WHERE host='10.9.9.9'")["n"] == 1, "second adoption reuses the device")
ok(j(post(hosts=[{"host": "bad host;rm", "driver": "demo"}], ssh_cred_id=ssh))["results"][0]["status"] == "failed", "hostile host value rejected")

# ---- permissions ----
v = app.test_client(); v.post("/api/login", json={"username": "view", "password": "viewer-password-1"})
ok(v.post("/api/adopt", json={"device_ids": [d1], "ssh_cred_id": ssh}, headers=H).status_code == 403, "viewer cannot adopt")
print("ALL PASS")
