"""OPNsense firewall/router through its REST API (API key + secret). Read-mostly: interfaces and traffic, link state,
VLANs, ARP/clients, gateway health, and config.xml backups. Rule/config push is intentionally not supported."""
import re
import zlib

from . import register
from .base import Driver, DriverError

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

UP = ("up", "active", "associated", "running")


def _rows(j):
    if isinstance(j, list):
        return j
    if isinstance(j, dict):
        for k in ("rows", "items", "data", "interfaces"):
            if isinstance(j.get(k), (list, dict)):
                v = j[k]
                return list(v.values()) if isinstance(v, dict) else v
    return []


def _int(v):
    try:
        return int(float(str(v).replace(",", "")))
    except (TypeError, ValueError):
        return 0


def media_speed(media):
    """'1000baseT <full-duplex>' -> 1000, '10Gbase-T' -> 10000, '2500Base-T' -> 2500"""
    m = re.search(r"(\d+)\s*(G)?base", media or "", re.I)
    if not m:
        return 0
    return int(m.group(1)) * (1000 if m.group(2) else 1)


def build_interfaces(info, traffic):
    """info: interfacesInfo rows (device, status, description, media); traffic: {name: {device, 'bytes received', ...}}."""
    tr = {}
    for t in (traffic.values() if isinstance(traffic, dict) else traffic or []):
        if isinstance(t, dict) and t.get("device"):
            tr[t["device"]] = t
    rows, seen = [], set()
    for i in _rows(info):
        dev = i.get("device") or i.get("identifier")
        if not dev or dev in seen:
            continue
        seen.add(dev)
        t = tr.get(dev, {})
        status = str(i.get("status", "")).lower()
        enabled = i.get("enabled")
        rows.append({"ifindex": zlib.crc32(dev.encode()) & 0x7FFFFFFF, "name": dev, "alias": i.get("description") or i.get("identifier") or "",
                     "admin": 2 if (enabled in (False, "0", 0) or status == "disabled") else 1, "oper": 1 if status in UP else 2,
                     "speed_mbps": media_speed(i.get("media") or i.get("media_raw")),
                     "in_octets": _int(t.get("bytes received")), "out_octets": _int(t.get("bytes transmitted")),
                     "in_errors": _int(t.get("input errors")), "out_errors": _int(t.get("output errors")),
                     "in_discards": _int(t.get("input drops") or t.get("dropped packets")), "out_discards": 0})
    for dev, t in tr.items():                          # interfaces that exist only in the traffic table
        if dev not in seen:
            rows.append({"ifindex": zlib.crc32(dev.encode()) & 0x7FFFFFFF, "name": dev, "alias": t.get("name") or "", "admin": 1,
                         "oper": 1 if _int(t.get("bytes received")) or _int(t.get("bytes transmitted")) else 2, "speed_mbps": 0,
                         "in_octets": _int(t.get("bytes received")), "out_octets": _int(t.get("bytes transmitted")),
                         "in_errors": _int(t.get("input errors")), "out_errors": _int(t.get("output errors")),
                         "in_discards": 0, "out_discards": 0})
    return rows


def build_vlans(items):
    by = {}
    for v in _rows(items):
        try:
            vid = int(v.get("tag"))
        except (TypeError, ValueError):
            continue
        d = by.setdefault(vid, {"vlan_id": vid, "name": v.get("descr") or v.get("description") or f"vlan{vid}", "tagged": [], "untagged": []})
        parent = v.get("if") or v.get("parent")
        if parent and parent not in d["tagged"]:
            d["tagged"].append(parent)                 # the parent port carries the VLAN tagged; OPNsense terminates it
    return sorted(by.values(), key=lambda x: x["vlan_id"])


def build_clients(arp, leases=None):
    names = {}
    for l in _rows(leases):
        if l.get("hwaddr") and l.get("hostname"):
            names[l["hwaddr"].lower()] = l["hostname"]
    out = []
    for a in _rows(arp):
        mac = (a.get("mac") or "").lower()
        if not mac or a.get("expired") in (True, "true", 1):
            continue
        out.append({"mac": mac, "ip": a.get("ip"), "kind": "arp", "port": a.get("intf_description") or a.get("intf"),
                    "hostname": a.get("hostname") or names.get(mac, "")})
    return out


@register
class OpnSense(Driver):
    key, vendor, label = "opnsense", "OPNsense", "OPNsense firewall (HTTPS API)"
    notes = ("Host = the firewall. Create an API key under System -> Access -> Users and use the KEY as username and the SECRET as "
             "password in a credential. Give that user read privileges for Diagnostics, Interfaces, Firmware, Backup and "
             "Dashboard widgets. Optional device vars: port (default 443), verify_tls, scheme. Config push is not supported.")
    hints = ("opnsense",)
    capabilities = {"interfaces", "backup", "vlans", "clients"}
    volatile = ()

    def _req(self, path):
        if requests is None:
            raise DriverError("python 'requests' missing")
        key, secret = self.cred.get("username"), self.cred.get("password")
        if not key or not secret:
            raise DriverError("OPNsense: credential needs the API key as username and the API secret as password")
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        url = f"{self.vars.get('scheme', 'https')}://{self.host}:{self.vars.get('port', 443)}{path}"
        try:
            r = requests.get(url, auth=(key, secret), timeout=15, verify=bool(self.vars.get("verify_tls", self.settings.get("verify_tls", False))))
        except requests.RequestException as e:
            raise DriverError(f"OPNsense API unreachable at {url}: {type(e).__name__}")
        if r.status_code in (401, 403):
            raise DriverError(f"OPNsense refused the API key for {path} (HTTP {r.status_code}): check the key/secret and the user's privileges")
        if r.status_code == 404:
            raise DriverError(f"OPNsense API {path}: not found (HTTP 404) - this OPNsense version may not offer it")
        if r.status_code != 200:
            raise DriverError(f"OPNsense API {path}: HTTP {r.status_code}")
        return r

    def _get(self, path):
        try:
            return self._req(path).json()
        except ValueError:
            raise DriverError(f"OPNsense API {path}: reply was not JSON (wrong port or a login page?)")

    def identify(self):
        j = self._get("/api/core/firmware/status")
        out = {"sysdescr": "OPNsense " + str(j.get("product_version") or j.get("product", {}).get("product_version") or "").strip()}
        out["firmware"] = out["sysdescr"].strip()
        try:
            t = self._get("/api/diagnostics/system/systemTime")
            m = re.match(r"(?:(\d+) days?,\s*)?(\d+):(\d+):(\d+)", str(t.get("uptime", "")))
            if m:
                d, hh, mm, ss = (int(x or 0) for x in m.groups())
                out["uptime_s"] = d * 86400 + hh * 3600 + mm * 60 + ss
        except DriverError:
            pass
        return out

    def interfaces(self):
        info = self._get("/api/interfaces/overview/interfacesInfo")
        try:
            traffic = self._get("/api/diagnostics/traffic/interface").get("interfaces", {})
        except DriverError:
            traffic = {}
        return build_interfaces(info, traffic)

    def vlans(self):
        return build_vlans(self._get("/api/interfaces/vlan_settings/searchItem"))

    def clients(self):
        arp = self._get("/api/diagnostics/interface/getArp")
        try:
            leases = self._get("/api/dhcpv4/leases/searchLease")
        except DriverError:
            leases = None
        return build_clients(arp, leases)

    def extra_checks(self):
        try:
            gw = self._get("/api/routes/gateway/status")
        except DriverError:
            return []
        out = []
        for g in _rows(gw):
            st = str(g.get("status_translated") or g.get("status") or "").lower()
            if g.get("name") and st:
                ok = st in ("online", "none", "up", "")
                out.append((f"gw:{g['name']}", ok, f"OPNsense gateway {g['name']} is {st}"))
        return out

    def get_config(self):
        text = self._req("/api/core/backup/download/this").text
        if "<opnsense" not in text:
            raise DriverError("OPNsense backup download did not return config.xml (user needs the 'Diagnostics: Configuration History' privilege)")
        text = re.sub(r"<revision>.*?</revision>", "", text, flags=re.S)          # changes on every save: not a config difference
        return self.normalize(text)
