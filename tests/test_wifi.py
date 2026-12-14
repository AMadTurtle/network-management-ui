import os, sys, tempfile, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import db, wifi, core
from nethub.drivers import linux_shell as L, unifi as U
from werkzeug.security import generate_password_hash
db.init()
bad = 0
def check(name, cond):
    global bad
    print(("PASS " if cond else "FAIL ") + name); bad += (not cond)

# --- validation (values end up inside uci / JSON payloads)
for evil in ["a'b", 'a"b', "a\\b", "a$(x)", "a`x`", "a\nb", "", "x" * 33]:
    try: wifi.build_ssid_spec({"name": evil}); check(f"ssid rejects {evil!r}", False)
    except wifi.SpecError: check(f"ssid rejects {evil!r}", True)
for evil in ["short", "pa'ss1234", "pa$ss1234", "x" * 64]:
    try: wifi.build_ssid_spec({"name": "ok", "passphrase": evil}); check(f"passphrase rejects {evil!r}", False)
    except wifi.SpecError: check(f"passphrase rejects {evil!r}", True)
for k, v in (("vlan", 5000), ("vlan", "x"), ("network", "a b"), ("security", "wep"), ("bands", "9g")):
    try: wifi.build_ssid_spec({"name": "ok", k: v}); check(f"{k}={v} rejected", False)
    except wifi.SpecError: check(f"{k}={v} rejected", True)
for r in ({"radio_id": "r0"}, {"radio_id": "r0", "channel": "999"}, {"radio_id": "r0", "width": "30"}, {"radio_id": "r0", "txpower": "99"}, {"radio_id": "r;rm", "channel": "6"}):
    try: wifi.build_radio_spec(r); check(f"radio rejects {r}", False)
    except wifi.SpecError: check(f"radio rejects {r}", True)

# --- OpenWrt
t = """wireless.radio0=wifi-device
wireless.radio0.channel='36'
wireless.radio0.band='5g'
wireless.radio0.htmode='VHT80'
wireless.radio0.txpower='20'
wireless.default_radio0=wifi-iface
wireless.default_radio0.device='radio0'
wireless.default_radio0.network='lan'
wireless.default_radio0.mode='ap'
wireless.default_radio0.ssid='Home'
wireless.default_radio0.encryption='psk2'
wireless.default_radio0.key='oldsecret1'
wireless.sta0=wifi-iface
wireless.sta0.device='radio0'
wireless.sta0.mode='sta'
wireless.sta0.ssid='Upstream'
"""
st = L.openwrt_wifi(t)
check("openwrt parse", len(st["ssids"]) == 2 and st["radios"][0]["width"] == "80" and not [s for s in st["ssids"] if s["name"] == "Upstream"][0]["editable"])
ln = L.openwrt_ssid_lines(st, {"name": "Home", "match": "Home", "security": "wpa3", "passphrase": "newsecret1", "enabled": True})
check("openwrt update lines", "set wireless.default_radio0.encryption='sae'" in ln and "set wireless.default_radio0.key='newsecret1'" in ln and not any(l.startswith("delete") for l in ln) and not any("sta0" in l for l in ln))
check("openwrt mask", "newsecret1" not in " ".join(L.mask_lines(ln, {})))
ln = L.openwrt_ssid_lines(st, {"name": "Guest", "security": "wpa2", "passphrase": "guestpass1", "network": "guest"})
check("openwrt create (5g radio only)", sum(l.endswith("=wifi-iface") for l in ln) == 1 and "network='guest'" in " ".join(ln))
try: L.openwrt_ssid_lines(st, {"name": "Guest2", "security": "wpa2"}); check("create needs passphrase", False)
except Exception: check("create needs passphrase", True)
ln = L.openwrt_radio_lines(st, {"radio_id": "radio0", "channel": "44", "width": "40", "txpower": "auto"})
check("openwrt radio", ln == ["set wireless.radio0.channel='44'", "set wireless.radio0.htmode='VHT40'", "delete wireless.radio0.txpower"])

# --- UniFi payloads
nets = [{"_id": "n1", "name": "Default", "purpose": "corporate"}, {"_id": "n20", "name": "IoT", "purpose": "corporate", "vlan_enabled": True, "vlan": "20"}]
w = U.unifi_wlan_payload(None, {"name": "G", "security": "wpa3", "passphrase": "abcdefgh", "vlan": 20}, nets, "ug", ["g1"])
check("unifi create payload", w["security"] == "wpapsk" and w["pmf_mode"] == "required" and w["networkconf_id"] == "n20" and w["x_passphrase"] == "abcdefgh" and w["usergroup_id"] == "ug")
cur = {"_id": "w1", "name": "Home", "security": "wpapsk", "x_passphrase": "keepme123", "networkconf_id": "n1", "enabled": True}
w = U.unifi_wlan_payload(cur, {"name": "Home", "enabled": False}, nets)
check("unifi update keeps passphrase", w["x_passphrase"] == "keepme123" and w["enabled"] is False and w["networkconf_id"] == "n1")
try: U.unifi_wlan_payload(cur, {"name": "Home", "vlan": 99}, nets); check("unifi unknown vlan", False)
except Exception as e: check("unifi unknown vlan", "no network for VLAN 99" in str(e))
rt = U.unifi_radio_table({"radio_table": [{"radio": "na", "channel": 36, "ht": "80"}]}, {"radio_id": "aa|na", "channel": "auto", "txpower": "12"})
check("unifi radio", rt == [{"radio": "na", "channel": "auto", "ht": "80", "tx_power_mode": "custom", "tx_power": 12}])

# --- API with simulated devices
def dev(n, h_, drv): return db.ex("INSERT INTO devices(name,host,vendor,driver,vars,created) VALUES(?,?,?,?,?,1)", (n, h_, "x", drv, "{}"))
a, b = dev("ap1", "10.0.0.1", "demo"), dev("ap2", "10.0.0.2", "demo"); dev("sw", "10.0.0.3", "generic")
from nethub.wsgi import app
db.ex("INSERT INTO users(username,pw_hash,role,created) VALUES('a',?,'admin',1)", (generate_password_hash("x" * 12),))
db.ex("INSERT INTO users(username,pw_hash,role,created) VALUES('v',?,'viewer',1)", (generate_password_hash("x" * 12),))
H = {"X-NetHub": "1"}
c = app.test_client(); c.post("/api/login", json={"username": "a", "password": "x" * 12}, headers=H)
o = c.get("/api/wifi").json
check("overview lists demo APs only", len(o["devices"]) == 2 and len(o["ssids"]) == 4 and len(o["radios"]) == 4)
SECRET = "supersecret99"
r = c.post("/api/wifi/ssid", json={"device_ids": [a, b], "name": "Corp", "match": "Corp", "passphrase": SECRET, "security": "wpa3"}, headers=H).json
check("dry run default, nothing changed", r["dry_run"] and all(x["status"] == "dry" for x in r["results"]) and o["ssids"][0]["security"] == "wpa2"
      and c.get("/api/wifi").json["ssids"][0]["security"] == "wpa2")
check("secret never echoed", SECRET not in json.dumps(r))
r = c.post("/api/wifi/ssid", json={"device_ids": [a, b], "name": "Corp", "match": "Corp", "passphrase": SECRET, "security": "wpa3", "dry_run": False}, headers=H).json
check("real run applied on both", [x["status"] for x in r["results"]] == ["ok", "ok"] and all(s["security"] == "wpa3" for s in c.get("/api/wifi").json["ssids"] if s["name"] == "Corp"))
check("secret not in results/jobs/events", SECRET not in json.dumps(r) and not db.q("SELECT 1 FROM jobs WHERE rendered LIKE ? OR output LIKE ?", (f"%{SECRET}%",) * 2)
      and not db.q("SELECT 1 FROM events WHERE message LIKE ?", (f"%{SECRET}%",)))
check("jobs + events logged", db.one("SELECT COUNT(*) n FROM jobs")["n"] == 2 and db.one("SELECT COUNT(*) n FROM events WHERE kind='wifi_changed'")["n"] == 2)
r = c.post("/api/wifi/ssid", json={"device_ids": [a], "name": "New1", "security": "wpa2", "passphrase": "pw123456", "vlan": 10, "dry_run": False}, headers=H).json
check("create new ssid", r["results"][0]["status"] == "ok" and any(s["name"] == "New1" for s in c.get("/api/wifi").json["ssids"]))
r = c.post("/api/wifi/radio", json={"device_id": a, "radio_id": "r1", "channel": "40", "width": "40", "dry_run": False}, headers=H).json
rad = [x for x in c.get("/api/wifi").json["radios"] if x["device_id"] == a and x["id"] == "r1"][0]
check("radio change", r["results"][0]["status"] == "ok" and rad["channel"] == "40" and rad["width"] == "40")
check("non-wifi device skipped", c.post("/api/wifi/ssid", json={"device_ids": [3], "name": "X"}, headers=H).json["results"][0]["status"] == "skipped")
check("bad input 400", c.post("/api/wifi/ssid", json={"device_ids": [a], "name": "a'b"}, headers=H).status_code == 400
      and c.post("/api/wifi/ssid", json={"name": "ok"}, headers=H).status_code == 400
      and c.post("/api/wifi/radio", json={"device_id": a, "radio_id": "r1"}, headers=H).status_code == 400)
v = app.test_client(); v.post("/api/login", json={"username": "v", "password": "x" * 12}, headers=H)
check("viewer can read, cannot write", v.get("/api/wifi").status_code == 200 and v.post("/api/wifi/ssid", json={"device_ids": [a], "name": "ok"}, headers=H).status_code == 403)
print("ALL PASS" if not bad else f"{bad} FAILED"); sys.exit(1 if bad else 0)
