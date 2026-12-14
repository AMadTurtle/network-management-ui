import os, sys, tempfile, csv, io, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import cli, db, crypto, export
from nethub.app import create_app
db.init()
bad = 0
def ok(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
c1 = db.ex("INSERT INTO credentials(name,data_enc) VALUES('v2',?)", (crypto.enc({"snmp_version": "2c", "community": "s3cretCOMM"}),))
c3 = db.ex("INSERT INTO credentials(name,data_enc) VALUES('v3',?)", (crypto.enc({"snmp_version": "3", "snmp_user": "mon", "snmp_level": "authPriv", "snmp_auth_proto": "SHA", "snmp_auth_pass": "AUTHpass99", "snmp_priv_pass": "PRIVpass99"}),))
db.ex("INSERT INTO devices(name,host,driver,cred_id,site,model) VALUES('sw1','10.0.0.1','demo',?,'HQ','S3850')", (c1,))
db.ex("INSERT INTO devices(name,host,driver,cred_id) VALUES('=cmd|calc','10.0.0.2','demo',?)", (c3,))
db.ex("INSERT INTO devices(name,host,driver) VALUES('nocred','10.0.0.3','demo')")
txt, name, mime = export.build("netbox-devices")
rows = list(csv.DictReader(io.StringIO(txt)))
ok("only SNMP devices by default", [r["name"] for r in rows] == ["'=cmd|calc", "sw1"] or len(rows) == 2)
ok("no secrets by default", not any(s in txt for s in ("s3cretCOMM", "AUTHpass99", "PRIVpass99")) and "cf_snmp_community" not in txt)
ok("formula injection neutralised", all(not r["name"].startswith("=") for r in rows))
sw = next(r for r in rows if r["name"] == "sw1")
ok("columns", sw["site"] == "HQ" and sw["device_type"] == "S3850" and sw["primary_ip4"] == "10.0.0.1/32" and sw["cf_snmp_version"] == "2c" and sw["role"] == "network-device")
txt2, _, _ = export.build("netbox-devices", True)
ok("secrets only on request", "s3cretCOMM" in txt2 and "AUTHpass99" in txt2 and "PRIVpass99" in txt2)
ok("all=include devices without cred", len(list(csv.DictReader(io.StringIO(export.build("netbox-devices", False, False)[0])))) == 3)
ok("fields csv v4/v3", "object_types" in export.build("netbox-fields", False, True, "4")[0] and "content_types" in export.build("netbox-fields", False, True, "3")[0]
   and "snmp_community" not in export.build("netbox-fields")[0] and "snmp_community" in export.build("netbox-fields", True)[0])
j = json.loads(export.build("json")[0]); ok("json", j["secrets_included"] is False and len(j["devices"]) == 2 and "snmp_community" not in j["devices"][0])
try: export.build("netbox-devices", False, True, "4", "bad;role"); ok("bad role refused", False)
except ValueError: ok("bad role refused", True)
app = create_app(); cli.add_user("admin", "correct-horse-battery"); cli.add_user("viewer", "viewer-pass-12345", "viewer") if "role" in cli.add_user.__code__.co_varnames else None
a = app.test_client(); a.post("/api/login", json={"username": "admin", "password": "correct-horse-battery"})
r = a.get("/api/export/snmp?format=netbox-devices"); ok("endpoint download", r.status_code == 200 and "attachment" in r.headers["Content-Disposition"] and b"s3cretCOMM" not in r.data)
r = a.get("/api/export/snmp?format=json&secrets=1"); ok("admin secrets", b"s3cretCOMM" in r.data)
ok("secret export logged", db.one("SELECT 1 x FROM events WHERE kind='export_secrets'") is not None)
ok("bad format 400", a.get("/api/export/snmp?format=xml").status_code == 400)
if "role" in cli.add_user.__code__.co_varnames:
    v = app.test_client(); v.post("/api/login", json={"username": "viewer", "password": "viewer-pass-12345"})
    ok("viewer: no secrets", v.get("/api/export/snmp?secrets=1").status_code == 403 and v.get("/api/export/snmp").status_code == 200)
sys.exit(1 if bad else 0)
