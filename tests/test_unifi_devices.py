import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp()
os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub.drivers import unifi
from nethub.drivers.unifi import UnifiDevice, port_vlans
from nethub import db, core, crypto

nets = [{"_id": "n1", "name": "Default", "purpose": "corporate"},
        {"_id": "n10", "name": "Users", "purpose": "corporate", "vlan_enabled": True, "vlan": "10"},
        {"_id": "n20", "name": "IoT", "purpose": "corporate", "vlan_enabled": True, "vlan": 20},
        {"_id": "w", "name": "WAN", "purpose": "wan"}]
profiles = [{"_id": "p_trunk", "native_networkconf_id": "n1", "tagged_vlan_mgmt": "auto", "excluded_networkconf_ids": []},
            {"_id": "p_block", "native_networkconf_id": "n10", "tagged_vlan_mgmt": "block_all"}]
sw = {"mac": "aa:bb:cc:00:00:01", "ip": "192.168.1.20", "model": "USW-24", "version": "7.0.1", "uptime": 5000, "port_table": [
    {"port_idx": 1, "name": "Uplink", "up": True, "enable": True, "speed": 1000, "rx_bytes": 10, "tx_bytes": 20, "rx_errors": 3,
     "portconf_id": "p_trunk", "excluded_networkconf_ids": ["n20"]},
    {"port_idx": 2, "up": False, "enable": True, "portconf_id": "p_block"},
    {"port_idx": 3, "up": True, "enable": True, "speed": 100, "native_networkconf_id": "n20", "tagged_vlan_mgmt": "custom",
     "excluded_networkconf_ids": ["n10"]}]}

rows = {r["vlan_id"]: r for r in port_vlans(sw, nets, profiles)}
assert set(rows) == {1, 10, 20}, rows                      # WAN skipped
assert rows[1]["untagged"] == ["Uplink"] and rows[10]["untagged"] == ["Port 2"] and rows[20]["untagged"] == ["Port 3"]
assert rows[10]["tagged"] == ["Uplink"] and rows[20]["tagged"] == [] and "Port 3" not in rows[10]["tagged"]
assert rows[1]["tagged"] == [] and "Port 2" not in rows[20]["tagged"]          # block_all
print("PASS port vlan membership")

db.init()
ctrl = db.ex("INSERT INTO devices(name,host,vendor,driver,vars,created) VALUES('ctl','192.168.1.1','Ubiquiti','ubiquiti_unifi','{}',1)")
cid = ctrl if isinstance(ctrl, int) else db.one("SELECT id FROM devices WHERE name='ctl'")["id"]
unifi.UnifiController.snapshot = lambda self: {"devs": [sw], "nets": nets, "profiles": profiles}
dev = {"host": "192.168.1.20", "vars": {"controller": cid, "unifi_mac": "AA:BB:CC:00:00:01"}}
u = UnifiDevice(dev, {}, {})
i = {r["name"]: r for r in u.interfaces()}
assert i["Uplink"]["oper"] == 1 and i["Uplink"]["in_errors"] == 3 and i["Port 2"]["oper"] == 2 and i["Uplink"]["speed_mbps"] == 1000
assert u.identify()["model"] == "USW-24" and u.identify()["uptime_s"] == 5000
assert {r["vlan_id"] for r in u.vlans()} == {1, 10, 20}
assert {r["vlan_id"] for r in unifi.UnifiController({"host": "h", "vars": {}}, {}, {}).vlans()} == {1, 10, 20}
try:
    UnifiDevice({"host": "x", "vars": {}}, {}, {}).interfaces(); raise SystemExit("FAIL no controller")
except unifi.DriverError as e:
    assert "controller" in str(e)
print("PASS unifi device driver")
print("ALL PASS")
