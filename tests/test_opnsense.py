import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub.drivers import opnsense as O, get
assert get("opnsense") is O.OpnSense
bad = 0
def check(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
info = {"rows": [{"device": "igb0", "status": "up", "description": "WAN", "media": "1000baseT <full-duplex>"},
                 {"device": "igb1", "status": "no carrier", "description": "LAN", "media": "Ethernet autoselect"},
                 {"device": "vlan0.10", "status": "up", "description": "IoT", "enabled": True},
                 {"device": "lo0", "status": "up", "enabled": False}]}
traffic = {"WAN": {"device": "igb0", "bytes received": "1,000", "bytes transmitted": "2000", "input errors": "4", "output errors": "1"},
           "IoT": {"device": "vlan0.10", "bytes received": "5", "bytes transmitted": "6"}}
r = {x["name"]: x for x in O.build_interfaces(info, traffic)}
check("interfaces", r["igb0"]["oper"] == 1 and r["igb0"]["speed_mbps"] == 1000 and r["igb0"]["in_octets"] == 1000 and r["igb0"]["in_errors"] == 4 and r["igb0"]["alias"] == "WAN")
check("link down + disabled", r["igb1"]["oper"] == 2 and r["lo0"]["admin"] == 2)
check("stable ifindex", O.build_interfaces(info, traffic)[0]["ifindex"] == O.build_interfaces(info, {})[0]["ifindex"])
check("media speeds", O.media_speed("10Gbase-T <full-duplex>") == 10000 and O.media_speed("2500Base-T") == 2500 and O.media_speed("autoselect") == 0)
v = O.build_vlans({"rows": [{"if": "igb1", "tag": "10", "descr": "IoT"}, {"if": "igb2", "tag": "10", "descr": "IoT"}, {"if": "igb1", "tag": "x"}]})
check("vlans", v == [{"vlan_id": 10, "name": "IoT", "tagged": ["igb1", "igb2"], "untagged": []}])
c = O.build_clients({"rows": [{"ip": "10.0.0.5", "mac": "AA:BB:CC:00:00:01", "intf_description": "LAN"}, {"ip": "10.0.0.6", "mac": "aa:bb:cc:00:00:02", "expired": True}]},
                    {"rows": [{"hwaddr": "aa:bb:cc:00:00:01", "hostname": "laptop"}]})
check("clients", len(c) == 1 and c[0]["hostname"] == "laptop" and c[0]["mac"] == "aa:bb:cc:00:00:01" and c[0]["port"] == "LAN")

class Resp:
    def __init__(s, code, js=None, text=""): s.status_code, s._j, s.text = code, js, text
    def json(s):
        if s._j is None: raise ValueError
        return s._j
calls = []
def fake_get(url, auth=None, timeout=None, verify=None):
    calls.append((url, auth, verify))
    p = url.split(":443")[-1]
    if auth != ("k", "s"): return Resp(401)
    return {"/api/core/firmware/status": Resp(200, {"product_version": "24.7.1"}),
            "/api/diagnostics/system/systemTime": Resp(200, {"uptime": "2 days, 01:02:03"}),
            "/api/routes/gateway/status": Resp(200, {"items": [{"name": "WAN_GW", "status_translated": "Offline"}, {"name": "B", "status_translated": "Online"}]}),
            "/api/core/backup/download/this": Resp(200, text="<opnsense><revision><time>1</time></revision><system/></opnsense>"),
            "/api/nope": Resp(404), "/api/html": Resp(200, None)}.get(p, Resp(500))
O.requests.get = fake_get
dev = lambda cred, vars_=None: O.OpnSense({"host": "fw", "vars": vars_ or {}}, cred, {})
o = dev({"username": "k", "password": "s"})
i = o.identify(); check("identify + uptime", i["firmware"] == "OPNsense 24.7.1" and i["uptime_s"] == 2 * 86400 + 3723)
check("gateway check flags offline", [(k, ok) for k, ok, _ in o.extra_checks()] == [("gw:WAN_GW", False), ("gw:B", True)])
check("backup drops revision", "<revision>" not in o.get_config() and "<opnsense>" in o.get_config())
check("verify_tls default off", calls[0][2] is False)
for cred, path, word in (({"username": "x", "password": "y"}, "/api/core/firmware/status", "refused"), ({"username": "k"}, "/x", "credential needs"),
                         ({"username": "k", "password": "s"}, "/api/nope", "not found"), ({"username": "k", "password": "s"}, "/api/html", "not JSON")):
    try: dev(cred)._get(path); check("error " + word, False)
    except O.DriverError as e: check("error " + word, word in str(e))
print("ALL PASS" if not bad else f"{bad} FAILED"); sys.exit(bool(bad))
