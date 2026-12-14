"""Ubiquiti UniFi Network controller (classic or UniFi OS): monitors adopted devices through the
controller API, backs up site settings, and can import adopted devices as inventory.

Logins are expensive and UniFi OS rate-limits them (HTTP 429), so the authenticated session is cached
across polls and a 429 puts the host into a cool-down instead of retrying."""
import json
import threading
import time

from . import register
from .base import Driver, DriverError

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

SESSION_TTL = 1800      # seconds a cached login is reused
COOLDOWN = 300          # seconds to leave a host alone after HTTP 429
_SESSIONS = {}          # (host, user) -> dict(session, base, prefix, ts)
_COOL = {}              # host -> monotonic time until which we do not try to log in
_lock = threading.Lock()
SNAPSHOT_TTL = 25       # seconds a controller snapshot is shared between devices
_SNAPS = {}


def site_networks(nets):
    """{vlan_id: {id, name}} for the LAN-type networks of a site (WAN / VPN entries are skipped)."""
    out = {}
    for n in nets or []:
        if n.get("purpose") in ("wan", "remote-user-vpn", "site-vpn", "vpn-client"):
            continue
        try:
            vid = int(n.get("vlan")) if n.get("vlan_enabled") and n.get("vlan") not in (None, "") else 1
        except (TypeError, ValueError):
            continue
        out.setdefault(vid, {"id": n.get("_id"), "name": n.get("name") or f"VLAN {vid}"})
    return out


def port_label(p):
    return p.get("name") or f"Port {p.get('port_idx')}"


def port_vlans(dev, nets, profiles):
    """VLAN membership of one UniFi device's ports: [{vlan_id, name, tagged:[ports], untagged:[ports]}]."""
    by_id = {}
    for n in nets or []:
        if n.get("purpose") in ("wan", "remote-user-vpn", "site-vpn", "vpn-client"):
            continue
        vid = int(n["vlan"]) if n.get("vlan_enabled") and str(n.get("vlan", "")).isdigit() else 1
        by_id[n.get("_id")] = (vid, n.get("name") or f"VLAN {vid}", bool(n.get("vlan_enabled")))
    default = next((i for i, v in by_id.items() if v[0] == 1), None)
    prof = {p.get("_id"): p for p in profiles or []}
    rows = {v[0]: {"vlan_id": v[0], "name": v[1], "tagged": [], "untagged": []} for v in by_id.values()}
    for p in dev.get("port_table") or []:
        pf = prof.get(p.get("portconf_id")) or {}
        pick = lambda k, d=None: p.get(k) if p.get(k) not in (None, "") else pf.get(k, d)
        native = pick("native_networkconf_id") or default
        mode = pick("tagged_vlan_mgmt", "auto")
        excluded = set(pick("excluded_networkconf_ids", []) or [])
        lab = port_label(p)
        if native in by_id:
            rows[by_id[native][0]]["untagged"].append(lab)
        if mode == "block_all":
            continue
        for nid, (vid, _, is_vlan) in by_id.items():
            if nid != native and nid not in excluded and is_vlan:
                rows[vid]["tagged"].append(lab)
    return sorted(rows.values(), key=lambda r: r["vlan_id"])


@register
class UnifiDevice(Driver):
    """A switch / gateway / AP adopted by a UniFi controller. It has no SNMP of its own to read here: ports,
    link state, counters, errors and VLAN membership come from the controller's API instead."""
    key, vendor, label = "unifi_device", "Ubiquiti", "UniFi switch / gateway / AP (read through the controller)"
    notes = ("Needs device vars {\"controller\": <id of the UniFi controller device in NetHub>, \"unifi_mac\": \"aa:bb:..\"}. "
             "'Import adopted devices' on the controller sets these up for you. No SNMP needed.")
    capabilities = {"interfaces", "vlans"}

    def _controller(self):
        from .. import core                      # late import: core imports the drivers package
        cid = self.vars.get("controller")
        cdev = core.load_device(int(cid)) if str(cid or "").isdigit() else None
        if not cdev or cdev["driver"] != UnifiController.key:
            raise DriverError("UniFi device: device var 'controller' must be the id of a UniFi controller device in NetHub")
        return UnifiController(cdev, core.load_cred(cdev.get("cred_id")), self.settings)

    def _me(self):
        snap = self._controller().snapshot()
        mac = str(self.vars.get("unifi_mac") or "").lower()
        for d in snap["devs"]:
            if (mac and str(d.get("mac", "")).lower() == mac) or (not mac and d.get("ip") == self.host):
                return d, snap
        raise DriverError("this device is not in the controller's adopted-device list (check var unifi_mac / the IP)")

    def identify(self):
        d, _ = self._me()
        out = {"sysdescr": f"UniFi {d.get('model', '')} {d.get('version', '')}".strip(), "model": d.get("model", ""),
               "firmware": d.get("version", "")}
        if d.get("uptime") is not None:
            out["uptime_s"] = int(d["uptime"])
        return out

    def interfaces(self):
        d, _ = self._me()
        rows = []
        for p in d.get("port_table") or []:
            up = 1 if p.get("up") else 2
            rows.append({"ifindex": int(p.get("port_idx") or 0), "name": port_label(p), "alias": p.get("name") or "",
                         "admin": 1 if p.get("enable", True) else 2, "oper": up, "speed_mbps": int(p.get("speed") or 0),
                         "in_octets": int(p.get("rx_bytes") or 0), "out_octets": int(p.get("tx_bytes") or 0),
                         "in_errors": int(p.get("rx_errors") or 0), "out_errors": int(p.get("tx_errors") or 0),
                         "in_discards": int(p.get("rx_dropped") or 0), "out_discards": int(p.get("tx_dropped") or 0)})
        return rows

    def vlans(self):
        d, snap = self._me()
        return port_vlans(d, snap["nets"], snap["profiles"]) if d.get("port_table") else None


@register
class UnifiController(Driver):
    key, vendor, label = "ubiquiti_unifi", "Ubiquiti", "UniFi Network controller (HTTPS API)"
    notes = ("Host = controller. Credentials need username/password of a LOCAL admin (no SSO/2FA). UniFi OS vs classic is "
             "auto-detected. Optional device vars: site (default 'default'), unifi_os, port, verify_tls. "
             "Tip: set this device's poll interval to 300 s. Config push is intentionally not supported.")
    capabilities = {"backup", "inventory", "clients", "vlans"}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._devs = None

    # ---- login (cached) ---------------------------------------------------
    def _login(self):
        if requests is None:
            raise DriverError("python 'requests' missing")
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        forced = self.vars.get("unifi_os")
        styles = [bool(forced)] if forced is not None else [True, False]
        creds = {"username": self.cred.get("username"), "password": self.cred.get("password")}
        if not creds["username"] or not creds["password"]:
            raise DriverError("UniFi: credential needs a username and password (a local admin account)")
        tried = []
        for os_style in styles:
            port = self.vars.get("port", 443 if os_style else 8443)
            base = f"https://{self.host}:{port}"
            login = "/api/auth/login" if os_style else "/api/login"
            s = requests.Session()
            s.verify = bool(self.vars.get("verify_tls", self.settings.get("verify_tls", False)))
            try:
                r = s.post(base + login, json=creds, timeout=10)
            except requests.RequestException as e:
                tried.append(f"{base}{login}: {type(e).__name__}")
                continue
            if r.status_code == 200:
                if os_style and "X-CSRF-Token" in r.headers:
                    s.headers["X-CSRF-Token"] = r.headers["X-CSRF-Token"]
                return {"session": s, "base": base, "prefix": "/proxy/network" if os_style else "", "ts": time.time()}
            if r.status_code == 429:
                _COOL[self.host] = time.monotonic() + COOLDOWN
                raise DriverError(f"UniFi is rate-limiting logins (HTTP 429) at {base}{login}. NetHub will not try again "
                                  f"for {COOLDOWN // 60} min. Wait for the lockout to clear; polling this device every "
                                  "300 s or more avoids it.")
            if r.status_code in (400, 401, 403):
                raise DriverError(f"UniFi rejected the login ({r.status_code}) at {base}{login}: use a LOCAL admin "
                                  "account (SSO/Ubiquiti-cloud accounts and 2FA do not work for API access)")
            tried.append(f"{base}{login}: HTTP {r.status_code}")
        raise DriverError("UniFi login failed - tried " + "; ".join(tried) +
                          '. Check the address, or set device vars {"unifi_os": true/false, "port": N}.')

    def _s(self, fresh=False):
        key = (self.host, self.cred.get("username"))
        with _lock:
            wait = _COOL.get(self.host, 0) - time.monotonic()
            if wait > 0:
                raise DriverError(f"UniFi login paused for {int(wait) + 1}s after HTTP 429 (rate limit). "
                                  "It will retry automatically.")
            c = _SESSIONS.get(key)
            if fresh or not c or time.time() - c["ts"] > SESSION_TTL:
                _SESSIONS.pop(key, None)
                c = _SESSIONS[key] = self._login()
        self.base, self.prefix = c["base"], c["prefix"]
        return c["session"]

    def _get(self, s, path):
        url = lambda: f"{self.base}{self.prefix}/api/s/{self.vars.get('site', 'default')}/{path}"
        r = s.get(url(), timeout=15)
        if r.status_code in (401, 403):             # cached session expired: log in once more
            s = self._s(fresh=True)
            r = s.get(url(), timeout=15)
        if r.status_code != 200:
            raise DriverError(f"UniFi API {path}: HTTP {r.status_code}")
        return r.json().get("data", [])

    def _devices(self):
        if self._devs is None:                      # one fetch per poll, shared by identify() and extra_checks()
            self._devs = self._get(self._s(), "stat/device")
        return self._devs

    # ---- driver interface ---------------------------------------------------
    def identify(self):
        return {"sysdescr": f"UniFi Network controller, {len(self._devices())} adopted devices"}

    def inventory(self):
        return [{"name": d.get("name") or d.get("mac"), "host": d.get("ip", ""), "model": d.get("model", ""),
                 "firmware": d.get("version", ""), "mac": d.get("mac", ""), "state": d.get("state")}
                for d in self._devices()]

    def snapshot(self):
        """Devices + networks + port profiles, fetched once per SNAPSHOT_TTL and shared by every UniFi device
        that is read through this controller (otherwise 20 switches would mean 20 sets of API calls per cycle)."""
        key = (self.host, self.vars.get("site", "default"))
        with _lock:
            c = _SNAPS.get(key)
            if c and time.time() - c["ts"] < SNAPSHOT_TTL:
                return c
        s = self._s()
        snap = {"ts": time.time(), "devs": self._get(s, "stat/device")}
        for k, path in (("nets", "rest/networkconf"), ("profiles", "rest/portconf")):
            try:
                snap[k] = self._get(s, path)
            except DriverError:
                snap[k] = []
        with _lock:
            _SNAPS[key] = snap
        return snap

    def vlan_rename_lines(self, vid, name):
        n = self._network(vid)
        return [f"rename UniFi network '{n.get('name')}' (VLAN {int(vid)}) -> '{name}'"]

    def _network(self, vid):
        for n in self.snapshot()["nets"]:
            if n.get("purpose") in ("wan", "remote-user-vpn", "site-vpn", "vpn-client"):
                continue
            v = int(n["vlan"]) if n.get("vlan_enabled") and str(n.get("vlan", "")).isdigit() else 1
            if v == int(vid):
                return n
        raise DriverError(f"UniFi: no network with VLAN {vid} on this site")

    def vlan_rename(self, vid, name):
        n = dict(self._network(vid))
        old, n["name"] = n.get("name"), name
        s = self._s()
        url = f"{self.base}{self.prefix}/api/s/{self.vars.get('site', 'default')}/rest/networkconf/{n['_id']}"
        r = s.put(url, json=n, timeout=15)
        if r.status_code in (401, 403):
            s = self._s(fresh=True)
            r = s.put(url, json=n, timeout=15)
        if r.status_code != 200:
            raise DriverError(f"UniFi refused the rename (HTTP {r.status_code}): {r.text[:150]}")
        with _lock:
            _SNAPS.pop((self.host, self.vars.get("site", "default")), None)
        return f"network {old!r} renamed to {name!r}"

    def vlans(self):
        """Networks defined in the controller (VLAN id + name); ports are reported by each UniFi device."""
        return [{"vlan_id": v, "name": n["name"], "tagged": [], "untagged": []}
                for v, n in sorted(site_networks(self.snapshot()["nets"]).items())]

    def clients(self):
        s = self._s()
        names = {d.get("mac"): d.get("name") or d.get("mac") for d in self._devices()}
        out = []
        for c in self._get(s, "stat/sta"):
            if not c.get("mac"):
                continue
            wired = bool(c.get("is_wired"))
            port = (f"{names.get(c.get('sw_mac'), c.get('sw_mac') or 'switch')} port {c.get('sw_port', '?')}" if wired
                    else names.get(c.get("ap_mac"), c.get("ap_mac") or "AP"))
            out.append({"mac": c["mac"].lower(), "kind": "wired" if wired else "wireless", "ip": c.get("ip", ""),
                        "hostname": c.get("hostname") or c.get("name") or "", "port": port, "vlan": c.get("vlan"),
                        "ssid": c.get("essid", "") if not wired else "", "signal": c.get("signal") or c.get("rssi")})
        return out

    def extra_checks(self):
        return [(f"unifi:{d['mac']}", d["state"] == 1,
                 f"UniFi device {d['name']} ({d['model']}) is {'connected' if d['state'] == 1 else 'NOT connected'}")
                for d in self.inventory()]

    def get_config(self):
        return json.dumps(self._get(self._s(), "rest/setting"), indent=2, sort_keys=True) + "\n"
