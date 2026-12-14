"""Proxmox VE host through its REST API (API token). Read-only: node network interfaces (bridges, bonds, VLANs), VLANs in use by
guests, guests as clients (MAC / bridge / VLAN tag / static IP), node and cluster health, and a text backup of the network
configuration plus every guest NIC (so changes show up in the config diff). With an SNMP community in the same credential,
per-port counters and LLDP neighbors come from snmpd on the host; the API has no traffic counters."""
import re
import zlib

from . import register
from .base import Driver, DriverError

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

MAC = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
NODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$")
MAX_GUESTS = 400


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def parse_nic(value):
    """'virtio=BC:24:11:AA:BB:CC,bridge=vmbr0,tag=20,firewall=1' (qemu) / 'name=eth0,bridge=vmbr0,hwaddr=..,ip=10.0.0.5/24,tag=20' (lxc)
    -> {mac, bridge, tag, ip, model/name}. Unparseable parts are ignored."""
    out = {}
    for n, part in enumerate(str(value or "").split(",")):
        k, _, v = part.partition("=")
        k, v = k.strip(), v.strip()
        if not v:
            continue
        if MAC.match(v) and k not in ("hwaddr",):
            out.setdefault("mac", v.lower())          # qemu: <model>=<MAC>
            out["model"] = k
        elif k == "hwaddr" and MAC.match(v):
            out["mac"] = v.lower()
        elif k in ("bridge", "name"):
            out[k] = v
        elif k == "tag" and v.isdigit() and 1 <= int(v) <= 4094:
            out["tag"] = int(v)
        elif k == "ip" and re.match(r"^\d{1,3}(\.\d{1,3}){3}(/\d+)?$", v):
            out["ip"] = v.split("/")[0]
    return out


def guest_nics(guests):
    """guests: [{vmid, name, type: qemu|lxc, node, status, config: {...}}] -> one row per NIC that has a MAC."""
    rows = []
    for g in guests:
        for key, val in sorted((g.get("config") or {}).items()):
            if not re.match(r"^net\d+$", key):
                continue
            n = parse_nic(val)
            if n.get("mac"):
                rows.append({"guest": g.get("name") or f"{g['type']}{g['vmid']}", "vmid": g["vmid"], "type": g["type"], "status": g.get("status", ""),
                             "nic": key, "mac": n["mac"], "bridge": n.get("bridge", ""), "tag": n.get("tag"), "ip": n.get("ip", ""), "raw": str(val)})
    return rows


def build_interfaces(net):
    rows = []
    for i in net or []:
        name = i.get("iface")
        if not name:
            continue
        active = bool(_int(i.get("active")))
        rows.append({"ifindex": zlib.crc32(name.encode()) & 0x7FFFFFFF, "name": name,
                     "alias": " · ".join(x for x in (i.get("type"), i.get("cidr") or i.get("address"), i.get("comments") and str(i["comments"]).strip()) if x),
                     "admin": 1 if (active or _int(i.get("autostart"))) else 2, "oper": 1 if active else 2, "speed_mbps": 0,
                     "in_octets": 0, "out_octets": 0, "in_errors": 0, "out_errors": 0, "in_discards": 0, "out_discards": 0})
    return rows


def build_vlans(net, nics):
    by = {}

    def vl(vid, name=None):
        return by.setdefault(vid, {"vlan_id": vid, "name": name or f"vlan{vid}", "tagged": [], "untagged": []})
    for i in net or []:
        vid = _int(i.get("vlan-id") or i.get("vlan_id"), 0)
        if not vid and i.get("type") == "vlan":
            m = re.search(r"\.(\d+)$|^vlan(\d+)$", i.get("iface", ""))
            vid = int(m.group(1) or m.group(2)) if m else 0
        if 1 <= vid <= 4094:
            d = vl(vid, (i.get("comments") or "").strip().split("\n")[0][:32] or None)
            raw = i.get("vlan-raw-device") or i.get("iface")
            if raw and raw not in d["tagged"]:
                d["tagged"].append(raw)
    for n in nics:
        if n["tag"]:
            d = vl(n["tag"])
            if n["bridge"] and n["bridge"] not in d["tagged"]:
                d["tagged"].append(n["bridge"])
            lbl = f"{n['guest']}:{n['nic']}"
            if lbl not in d["untagged"]:
                d["untagged"].append(lbl)
    return sorted(by.values(), key=lambda x: x["vlan_id"])


def build_guests(resources, configs):
    """resources: /cluster/resources?type=vm rows; configs: {(node, type, vmid): config dict} -> one row per VM / container / template."""
    rows = []
    for r in resources or []:
        if r.get("type") not in ("qemu", "lxc") or not _int(r.get("vmid")):
            continue
        cfg = configs.get((r.get("node"), r["type"], _int(r["vmid"]))) or {}
        nics = [{"nic": n["nic"], "mac": n["mac"], "bridge": n["bridge"], "vlan": n["tag"], "ip": n["ip"]}
                for n in guest_nics([{"vmid": _int(r["vmid"]), "name": r.get("name"), "type": r["type"], "config": cfg}])]
        rows.append({"vmid": _int(r["vmid"]), "name": str(r.get("name") or f"{r['type']}{r['vmid']}")[:80], "type": r["type"], "node": str(r.get("node") or "")[:63],
                     "status": "template" if _int(r.get("template")) else str(r.get("status") or "unknown"), "cpus": _int(r.get("maxcpu")),
                     "cpu_pct": round(float(r.get("cpu") or 0) * 100, 1), "mem": _int(r.get("mem")), "maxmem": _int(r.get("maxmem")),
                     "disk": _int(r.get("maxdisk")), "uptime_s": _int(r.get("uptime")), "tags": str(r.get("tags") or "")[:120], "nics": nics})
    return sorted(rows, key=lambda g: (g["node"], g["vmid"]))


def build_clients(nics):
    return [{"mac": n["mac"], "kind": "wired", "ip": n["ip"], "hostname": n["guest"], "port": f"{n['bridge'] or 'vmbr?'} ({n['type']} {n['vmid']} {n['nic']})",
             "vlan": n["tag"]} for n in nics]


def render_config(net, nics):
    """Deterministic text for backups/diffs: sorted network interfaces, then guest NICs."""
    lines = []
    for i in sorted(net or [], key=lambda x: str(x.get("iface"))):
        lines.append(f"iface {i.get('iface')} type={i.get('type')}")
        for k in sorted(i):
            if k not in ("iface", "type", "active", "exists", "families", "method6", "priority") and i[k] not in (None, ""):
                lines.append(f"  {k} {str(i[k]).replace(chr(10), ' ')}")
    lines.append("")
    for n in sorted(nics, key=lambda x: (x["vmid"], x["nic"])):
        lines.append(f"{n['type']} {n['vmid']} {n['guest']} {n['nic']}: {n['raw']}")
    return "\n".join(lines) + "\n"


@register
class Proxmox(Driver):
    key, vendor, label = "proxmox", "Proxmox", "Proxmox VE host (HTTPS API)"
    notes = ("Host = a Proxmox node (any node of a cluster). Create an API token (Datacenter -> Permissions -> API Tokens, e.g. root@pam!nethub, "
             "ideally a read-only user with the PVEAuditor role) and put 'user@realm!tokenid' in the credential's username and the token secret "
             "in its password. Optional device vars: port (default 8006), node (default: the node you connected to), verify_tls. Read-only. "
             "Add an SNMP community to the same credential (install snmpd on the host) to get port counters and LLDP neighbors.")
    hints = ("proxmox", "pve-manager", "pve ")
    capabilities = {"interfaces", "backup", "vlans", "clients", "guests"}
    volatile = ()

    def caps(self):
        c = set(self.capabilities)
        if self.has_snmp():
            c.add("neighbors")
        return c

    # --- API plumbing ---
    def _get(self, path):
        if requests is None:
            raise DriverError("python 'requests' missing")
        tok, secret = self.cred.get("username"), self.cred.get("password")
        if not tok or not secret or "!" not in tok:
            raise DriverError("Proxmox: credential needs the API token id (user@realm!tokenname) as username and the token secret as password")
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        url = f"https://{self.host}:{self.vars.get('port', 8006)}/api2/json{path}"
        try:
            r = requests.get(url, headers={"Authorization": f"PVEAPIToken={tok}={secret}"}, timeout=15,
                             verify=bool(self.vars.get("verify_tls", self.settings.get("verify_tls", False))))
        except requests.RequestException as e:
            raise DriverError(f"Proxmox API unreachable at {self.host}:{self.vars.get('port', 8006)}: {type(e).__name__}")
        if r.status_code in (401, 403):
            raise DriverError(f"Proxmox refused the API token for {path} (HTTP {r.status_code}): check the token id/secret and that the token has the PVEAuditor role (and privilege separation matches)")
        if r.status_code != 200:
            raise DriverError(f"Proxmox API {path}: HTTP {r.status_code}")
        try:
            return r.json().get("data")
        except ValueError:
            raise DriverError(f"Proxmox API {path}: reply was not JSON (wrong port?)")

    def _node(self):
        n = self.vars.get("node")
        if n:
            if not NODE.match(str(n)):
                raise DriverError("device var node: letters, digits, . and - only")
            return str(n)
        try:
            st = self._get("/cluster/status") or []
        except DriverError:
            st = []
        for s in st:
            if s.get("type") == "node" and s.get("local") and NODE.match(str(s.get("name", ""))):
                return s["name"]
        nodes = self._get("/nodes") or []
        for s in nodes:
            if NODE.match(str(s.get("node", ""))):
                return s["node"]
        raise DriverError("Proxmox: no node found")

    def _guests(self, node):
        out = []
        for kind in ("qemu", "lxc"):
            for g in (self._get(f"/nodes/{node}/{kind}") or [])[:MAX_GUESTS]:
                vmid = _int(g.get("vmid"))
                if not vmid:
                    continue
                try:
                    cfg = self._get(f"/nodes/{node}/{kind}/{vmid}/config") or {}
                except DriverError:
                    cfg = {}
                out.append({"vmid": vmid, "name": g.get("name"), "type": kind, "status": g.get("status", ""), "config": cfg})
        return out

    def guests(self):
        """Every VM and container of the cluster (one API call), with NIC details from each guest's config."""
        res = [r for r in (self._get("/cluster/resources?type=vm") or []) if r.get("type") in ("qemu", "lxc")]
        if not res:                                                  # standalone node without cluster resources
            node = self._node()
            res = [dict(g, type=k, node=node) for k in ("qemu", "lxc") for g in (self._get(f"/nodes/{node}/{k}") or [])]
        configs = {}
        for r in res[:MAX_GUESTS]:
            if NODE.match(str(r.get("node", ""))) and _int(r.get("vmid")):
                try:
                    configs[(r["node"], r["type"], _int(r["vmid"]))] = self._get(f"/nodes/{r['node']}/{r['type']}/{_int(r['vmid'])}/config") or {}
                except DriverError:
                    pass
        return build_guests(res, configs)

    # --- capabilities ---
    def identify(self):
        v = self._get("/version") or {}
        out = {"sysdescr": "Proxmox VE " + str(v.get("version", "")).strip()}
        out["firmware"] = out["sysdescr"].strip()
        try:
            st = self._get(f"/nodes/{self._node()}/status") or {}
            if st.get("uptime") is not None:
                out["uptime_s"] = _int(st["uptime"])
            if (st.get("cpuinfo") or {}).get("model"):
                out["model"] = str(st["cpuinfo"]["model"])[:60]
        except DriverError:
            pass
        return out

    def interfaces(self):
        if self.has_snmp():
            return super().interfaces()                      # real counters and speeds from snmpd on the host
        return build_interfaces(self._get(f"/nodes/{self._node()}/network"))

    def vlans(self):
        node = self._node()
        return build_vlans(self._get(f"/nodes/{node}/network"), guest_nics(self._guests(node)))

    def clients(self):
        return build_clients(guest_nics(self._guests(self._node())))

    def get_config(self):
        node = self._node()
        return self.normalize(render_config(self._get(f"/nodes/{node}/network"), guest_nics(self._guests(node))))

    def extra_checks(self):
        try:
            st = self._get("/cluster/status") or []
        except DriverError:
            return []
        out = []
        for s in st:
            if s.get("type") == "node" and s.get("name"):
                out.append((f"pve-node:{s['name']}", bool(_int(s.get("online"))), f"Proxmox node {s['name']} is {'online' if _int(s.get('online')) else 'OFFLINE'}"))
            if s.get("type") == "cluster" and s.get("quorate") is not None:
                out.append(("pve-quorum", bool(_int(s["quorate"])), f"Proxmox cluster {s.get('name', '')} {'has quorum' if _int(s['quorate']) else 'has LOST QUORUM'}"))
        return out
