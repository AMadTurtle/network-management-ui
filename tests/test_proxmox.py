import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub.drivers import proxmox as P, get
assert get("proxmox") is P.Proxmox
bad = 0
def check(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
check("qemu nic", P.parse_nic("virtio=BC:24:11:AA:BB:CC,bridge=vmbr0,tag=20,firewall=1") == {"mac": "bc:24:11:aa:bb:cc", "model": "virtio", "bridge": "vmbr0", "tag": 20})
check("lxc nic", P.parse_nic("name=eth0,bridge=vmbr1,hwaddr=BC:24:11:00:00:01,ip=10.0.0.5/24,gw=10.0.0.1,tag=30") == {"name": "eth0", "bridge": "vmbr1", "mac": "bc:24:11:00:00:01", "ip": "10.0.0.5", "tag": 30})
check("dhcp / bad tag / junk ignored", "ip" not in P.parse_nic("name=eth0,hwaddr=BC:24:11:00:00:01,ip=dhcp,tag=99999;reload") and "tag" not in P.parse_nic("virtio=BC:24:11:00:00:02,tag=99999"))
net = [{"iface": "eno1", "type": "eth", "active": 1}, {"iface": "vmbr0", "type": "bridge", "active": 1, "cidr": "192.168.1.10/24", "bridge_ports": "eno1", "bridge_vlan_aware": 1, "comments": "main"},
       {"iface": "eno2", "type": "eth", "active": 0, "autostart": 0}, {"iface": "eno1.50", "type": "vlan", "active": 1, "vlan-raw-device": "eno1", "vlan-id": 50, "comments": "cameras"}, {"type": "eth"}]
r = {x["name"]: x for x in P.build_interfaces(net)}
check("interfaces", r["eno1"]["oper"] == 1 and r["eno2"]["oper"] == 2 and r["eno2"]["admin"] == 2 and "192.168.1.10/24" in r["vmbr0"]["alias"] and len(r) == 4)
guests = [{"vmid": 100, "name": "web", "type": "qemu", "status": "running", "config": {"net0": "virtio=BC:24:11:AA:BB:CC,bridge=vmbr0,tag=20", "net1": "virtio=BC:24:11:AA:BB:CD,bridge=vmbr0", "memory": 2048}},
          {"vmid": 101, "name": "dns", "type": "lxc", "status": "running", "config": {"net0": "name=eth0,bridge=vmbr0,hwaddr=BC:24:11:00:00:01,ip=192.168.1.53/24,tag=20"}}]
nics = P.guest_nics(guests)
check("guest nics", len(nics) == 3 and {n["nic"] for n in nics} == {"net0", "net1"})
v = {x["vlan_id"]: x for x in P.build_vlans(net, nics)}
check("vlans from vlan ifaces + guest tags", v[50]["tagged"] == ["eno1"] and v[50]["name"] == "cameras" and v[20]["tagged"] == ["vmbr0"] and v[20]["untagged"] == ["web:net0", "dns:net0"])
c = P.build_clients(nics)
check("clients", len(c) == 3 and next(x for x in c if x["hostname"] == "dns")["ip"] == "192.168.1.53" and c[0]["vlan"] == 20 and "vmbr0" in c[0]["port"])
cfg = P.render_config(net, nics)
check("config text deterministic + has guest nics", cfg == P.render_config(list(reversed(net)), list(reversed(nics))) and "qemu 100 web net0:" in cfg and "iface vmbr0 type=bridge" in cfg and "active" not in cfg)

class Resp:
    def __init__(s, code, data=None, js=True): s.status_code, s._d, s._js = code, data, js
    def json(s):
        if not s._js: raise ValueError
        return {"data": s._d}
calls = []
def fake_get(url, headers=None, timeout=None, verify=None):
    calls.append((url, headers, verify))
    p = url.split("/api2/json")[1]
    if headers.get("Authorization") != "PVEAPIToken=root@pam!nh=sekret": return Resp(401)
    T = {"/version": {"version": "8.2.2"}, "/cluster/status": [{"type": "cluster", "name": "lab", "quorate": 1}, {"type": "node", "name": "pve1", "local": 1, "online": 1}, {"type": "node", "name": "pve2", "online": 0}],
         "/nodes/pve1/status": {"uptime": 4000, "cpuinfo": {"model": "Xeon"}}, "/nodes/pve1/network": net,
         "/nodes/pve1/qemu": [{"vmid": 100, "name": "web", "status": "running"}], "/nodes/pve1/lxc": [{"vmid": 101, "name": "dns", "status": "running"}],
         "/nodes/pve1/qemu/100/config": guests[0]["config"], "/nodes/pve1/lxc/101/config": guests[1]["config"]}
    return Resp(200, T[p]) if p in T else (Resp(200, None, js=False) if p == "/html" else Resp(500))
P.requests.get = fake_get
mk = lambda cred, v=None, host="pve1.lan": P.Proxmox({"host": host, "vars": v or {}}, cred, {})
ok = {"username": "root@pam!nh", "password": "sekret"}
p = mk(ok)
i = p.identify(); check("identify", i["firmware"] == "Proxmox VE 8.2.2" and i["uptime_s"] == 4000 and i["model"] == "Xeon")
check("local node + url + token header + port", p._node() == "pve1" and calls[0][0].startswith("https://pve1.lan:8006/api2/json") and calls[0][2] is False)
check("api interfaces", len(p.interfaces()) == 4 and len(p.vlans()) == 2 and len(p.clients()) == 3 and "qemu 100 web net0" in p.get_config())
check("health checks", [(k, o) for k, o, _ in p.extra_checks()] == [("pve-quorum", True), ("pve-node:pve1", True), ("pve-node:pve2", False)] or sorted((k, o) for k, o, _ in p.extra_checks()) == sorted([("pve-quorum", True), ("pve-node:pve1", True), ("pve-node:pve2", False)]))
check("neighbors cap only with snmp", "neighbors" not in p.caps() and "neighbors" in mk(dict(ok, community="x")).caps())
for cred, v, word in (({"username": "root@pam!nh", "password": "wrong"}, None, "refused"), ({"username": "root@pam", "password": "x"}, None, "token id"), (ok, {"node": "x;rm"}, "letters")):
    try: mk(cred, v)._node() if v else mk(cred)._get("/version"); check("error " + word, False)
    except P.DriverError as e: check("error " + word, word in str(e) and "sekret" not in str(e) and "wrong" not in str(e))
print("ALL PASS" if not bad else f"{bad} FAILED"); sys.exit(bool(bad))
