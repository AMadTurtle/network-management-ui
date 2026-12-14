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


def port_rows(d, wan_info=None):
    """Interface rows from a UniFi device's port_table. WAN ports get their address and ISP in the description."""
    wan_info = wan_info or {}
    rows = []
    for p in d.get("port_table") or []:
        alias = p.get("name") or ""
        w = wan_info.get(p.get("network_name") or "")
        if w:
            alias = " · ".join(x for x in (f"{w['label']}", w.get("ip"), w.get("isp")) if x)
        rows.append({"ifindex": int(p.get("port_idx") or 0), "name": port_label(p), "alias": alias,
                     "admin": 1 if p.get("enable", True) else 2, "oper": 1 if p.get("up") else 2, "speed_mbps": int(p.get("speed") or 0),
                     "in_octets": int(p.get("rx_bytes") or 0), "out_octets": int(p.get("tx_bytes") or 0),
                     "in_errors": int(p.get("rx_errors") or 0), "out_errors": int(p.get("tx_errors") or 0),
                     "in_discards": int(p.get("rx_dropped") or 0), "out_discards": int(p.get("tx_dropped") or 0)})
    return rows


def unifi_neighbors(d):
    """LLDP neighbours from a UniFi device's lldp_table (field names vary a little between firmware versions)."""
    by_idx = {int(p.get("port_idx") or 0): port_label(p) for p in d.get("port_table") or []}
    rows = []
    for e in d.get("lldp_table") or []:
        if not isinstance(e, dict):
            continue
        idx = e.get("local_port_idx")
        port = by_idx.get(int(idx)) if str(idx or "").isdigit() else None
        port = port or e.get("local_port_name") or (f"Port {idx}" if idx is not None else "")
        rows.append({"port": str(port), "proto": "lldp", "name": e.get("chassis_name") or e.get("chassis_descr") or e.get("chassis_id") or "",
                     "remote_port": e.get("port_id") or e.get("port_descr") or "", "descr": str(e.get("chassis_descr") or "")[:200],
                     "chassis": e.get("chassis_id") or ""})
    return rows


def find_gateway(devs, host):
    """The UniFi gateway (UDM / UDM Pro / UCG / USG / UXG): the device at the controller's own address, else the first gateway."""
    for d in devs:
        if d.get("ip") == host and d.get("port_table"):
            return d
    return next((d for d in devs if d.get("type") in ("udm", "ugw", "uxg", "ucg") or str(d.get("model", "")).startswith(("UDM", "UDR", "UCG", "UXG", "UGW"))), None)


def wan_list(gw, health=None):
    """[{name, port, up, ip, gateway, netmask, dns, type, speed_mbps, uptime_s, rx_bytes, tx_bytes, isp, latency_ms, down_mbps, up_mbps}]"""
    if not gw:
        return []
    h = next((x for x in health or [] if x.get("subsystem") == "wan"), {})
    out = []
    for i, key in enumerate(("wan1", "wan2", "wan3")):
        w = gw.get(key)
        if not isinstance(w, dict) or not (w.get("ip") or w.get("up") is not None):
            continue
        primary = i == 0
        ports = [port_label(p) for p in gw.get("port_table") or [] if p.get("network_name") == ("wan" if i == 0 else f"wan{i + 1}")]
        out.append({"name": f"WAN{'' if primary else i + 1}", "ports": ports, "up": bool(w.get("up")), "ip": w.get("ip") or "", "gateway": w.get("gateway") or "",
                    "netmask": w.get("netmask") or "", "dns": w.get("dns") or [], "type": w.get("type") or w.get("ifname") or "",
                    "speed_mbps": int(w.get("speed") or 0), "uptime_s": int(w.get("uptime") or 0), "rx_bytes": int(w.get("rx_bytes") or 0),
                    "tx_bytes": int(w.get("tx_bytes") or 0), "isp": (h.get("isp_name") or "") if primary else "",
                    "latency_ms": h.get("latency") if primary else None, "down_mbps": h.get("xput_down") if primary else None,
                    "up_mbps": h.get("xput_up") if primary else None})
    return out


def wan_labels(gw, health=None):
    return {("wan" if i == 0 else f"wan{i + 1}"): {"label": w["name"], "ip": w["ip"], "isp": w["isp"]} for i, w in enumerate(wan_list(gw, health))} if gw else {}


@register
class UnifiDevice(Driver):
    """A switch / gateway / AP adopted by a UniFi controller. It has no SNMP of its own to read here: ports,
    link state, counters, errors and VLAN membership come from the controller's API instead."""
    key, vendor, label = "unifi_device", "Ubiquiti", "UniFi switch / gateway / AP (read through the controller)"
    notes = ("Needs device vars {\"controller\": <id of the UniFi controller device in NetHub>, \"unifi_mac\": \"aa:bb:..\"}. "
             "'Import adopted devices' on the controller sets these up for you. No SNMP needed.")
    capabilities = {"interfaces", "vlans", "neighbors"}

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
        d, snap = self._me()
        return port_rows(d, wan_labels(d) if d.get("wan1") else None)

    def neighbors(self):
        return unifi_neighbors(self._me()[0])

    def vlans(self):
        d, snap = self._me()
        return port_vlans(d, snap["nets"], snap["profiles"]) if d.get("port_table") else None


# ---- WiFi (UniFi WLANs and AP radios) --------------------------------------------------------------------
BAND = {"ng": "2g", "na": "5g", "6e": "6g"}


def unifi_security(w):
    if w.get("security") == "open":
        return "open"
    if w.get("security") != "wpapsk":
        return "other"                       # enterprise / WEP: shown, never edited
    if w.get("wpa3_transition"):
        return "wpa2/wpa3"
    return "wpa3" if (w.get("wpa_mode") == "wpa3" or (w.get("wpa3_support") and w.get("pmf_mode") == "required")) else "wpa2"


def unifi_wifi(wlans, nets, devs):
    vids = {}
    for n in nets or []:
        vids[n.get("_id")] = int(n["vlan"]) if n.get("vlan_enabled") and str(n.get("vlan", "")).isdigit() else 1
    ssids = [{"id": w["_id"], "name": w.get("name", ""), "enabled": bool(w.get("enabled", True)), "security": unifi_security(w),
              "vlan": vids.get(w.get("networkconf_id"), int(w["vlan"]) if w.get("vlan_enabled") and str(w.get("vlan", "")).isdigit() else None),
              "network": "", "hidden": bool(w.get("hide_ssid")), "bands": list(w.get("wlan_bands") or []) or ["2g", "5g"],
              "editable": unifi_security(w) != "other"} for w in wlans]
    radios = []
    for d in devs:
        stats = {r.get("radio"): r for r in d.get("radio_table_stats") or []}
        for r in d.get("radio_table") or []:
            radios.append({"id": f"{d.get('mac')}|{r.get('radio')}", "label": f"{d.get('name') or d.get('mac')} {BAND.get(r.get('radio'), r.get('radio'))}",
                           "band": BAND.get(r.get("radio"), r.get("radio")), "channel": str(r.get("channel", "auto")),
                           "actual_channel": (stats.get(r.get("radio")) or {}).get("channel"), "width": str(r.get("ht", "")),
                           "txpower": "auto" if r.get("tx_power_mode", "auto") == "auto" else str(r.get("tx_power", "")),
                           "device_mac": d.get("mac")})
    return {"ssids": ssids, "radios": radios}


def unifi_wlan_payload(existing, spec, nets, usergroup_id=None, ap_group_ids=None):
    """Full wlanconf object for a PUT (existing given) or POST. Only fields present in spec are changed."""
    w = dict(existing) if existing else {"enabled": True, "wlan_bands": ["2g", "5g"], "security": "open", "name": spec["name"],
                                          "usergroup_id": usergroup_id, "ap_group_ids": ap_group_ids or [], "mac_filter_enabled": False,
                                          "wlan_band": "both", "vlan_enabled": False}
    if spec.get("name"):
        w["name"] = spec["name"]
    sec = spec.get("security")
    if sec == "open":
        w.update(security="open", wpa3_support=False, wpa3_transition=False, pmf_mode="disabled")
        w.pop("x_passphrase", None)
    elif sec:
        w.update(security="wpapsk", wpa_mode="wpa2", wpa_enc="ccmp", wpa3_support=sec != "wpa2", wpa3_transition=sec == "wpa2/wpa3",
                 pmf_mode={"wpa2": "disabled", "wpa3": "required", "wpa2/wpa3": "optional"}[sec])
    if spec.get("passphrase"):
        w["x_passphrase"] = spec["passphrase"]
    if spec.get("hidden") is not None:
        w["hide_ssid"] = bool(spec["hidden"])
    if spec.get("enabled") is not None:
        w["enabled"] = bool(spec["enabled"])
    if not existing and spec.get("bands") in ("2g", "5g"):
        w["wlan_bands"] = [spec["bands"]]
        w["wlan_band"] = spec["bands"]
    if spec.get("vlan") is not None:
        by_vid = {}
        for n in nets or []:
            if n.get("purpose") in ("wan", "remote-user-vpn", "site-vpn", "vpn-client"):
                continue
            v = int(n["vlan"]) if n.get("vlan_enabled") and str(n.get("vlan", "")).isdigit() else 1
            by_vid.setdefault(v, n["_id"])
        if spec["vlan"] not in by_vid:
            raise DriverError(f"the controller has no network for VLAN {spec['vlan']}: create it in UniFi first")
        w["networkconf_id"] = by_vid[spec["vlan"]]
        w["vlan_enabled"] = False
    return w


def unifi_radio_table(dev, spec):
    mac, _, radio = spec["radio_id"].partition("|")
    table = [dict(r) for r in dev.get("radio_table") or []]
    r = next((x for x in table if x.get("radio") == radio), None)
    if r is None:
        raise DriverError("that radio is not on this access point")
    if spec.get("channel") is not None:
        r["channel"] = "auto" if spec["channel"] == "auto" else int(spec["channel"])
    if spec.get("width"):
        r["ht"] = str(spec["width"])
    if spec.get("txpower") is not None:
        if spec["txpower"] == "auto":
            r["tx_power_mode"] = "auto"
        else:
            r.update(tx_power_mode="custom", tx_power=int(spec["txpower"]))
    return table


@register
class UnifiController(Driver):
    key, vendor, label = "ubiquiti_unifi", "Ubiquiti", "UniFi Network controller (HTTPS API)"
    notes = ("Host = controller. Credentials need username/password of a LOCAL admin (no SSO/2FA). UniFi OS vs classic is "
             "auto-detected. Optional device vars: site (default 'default'), unifi_os, port, verify_tls. "
             "Tip: set this device's poll interval to 300 s. Config push is intentionally not supported.")
    capabilities = {"backup", "inventory", "clients", "vlans", "wifi", "interfaces", "wan"}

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


    # ---- WiFi ----
    def _wlans(self):
        return self._get(self._s(), "rest/wlanconf")

    def wifi(self):
        snap = self.snapshot()
        return unifi_wifi(self._wlans(), snap["nets"], snap["devs"])

    def _wlan_plan(self, spec):
        wl = self._wlans()
        match = spec.get("match") or spec["name"]
        cur = next((w for w in wl if w.get("name") == match), None)
        if cur is not None and unifi_security(cur) == "other":
            raise DriverError("this SSID uses enterprise/WEP security, which NetHub does not edit")
        nets = self.snapshot()["nets"]
        extra = {}
        if cur is None:
            if not spec.get("security") or (spec["security"] != "open" and not spec.get("passphrase")):
                raise DriverError("creating an SSID needs a security type and (unless open) a passphrase")
            try:
                ug = self._get(self._s(), "rest/usergroup")
                extra["usergroup_id"] = next((g["_id"] for g in ug if g.get("name") == "Default"), ug[0]["_id"])
            except (DriverError, IndexError, KeyError):
                pass
            try:
                s = self._s()
                r = s.get(f"{self.base}{self.prefix}/v2/api/site/{self.vars.get('site', 'default')}/apgroups", timeout=15)
                extra["ap_group_ids"] = [g["_id"] for g in r.json()] if r.status_code == 200 else []
            except Exception:
                extra["ap_group_ids"] = []
        return cur, unifi_wlan_payload(cur, spec, nets, **extra)

    def wifi_plan_ssid(self, spec):
        cur, w = self._wlan_plan(spec)
        shown = {k: ("********" if k == "x_passphrase" else v) for k, v in w.items()
                 if cur is None or cur.get(k) != v}
        return [("UPDATE" if cur else "CREATE") + f" WLAN '{w['name']}' on the controller: " + json.dumps(shown, sort_keys=True)]

    def wifi_set_ssid(self, spec):
        cur, w = self._wlan_plan(spec)
        s = self._s()
        url = f"{self.base}{self.prefix}/api/s/{self.vars.get('site', 'default')}/rest/wlanconf" + (f"/{cur['_id']}" if cur else "")
        r = (s.put if cur else s.post)(url, json=w, timeout=20)
        if r.status_code in (401, 403):
            s = self._s(fresh=True)
            r = (s.put if cur else s.post)(url, json=w, timeout=20)
        if r.status_code != 200:
            raise DriverError(f"UniFi refused the WLAN change (HTTP {r.status_code}): {r.text[:200]}")
        return ("updated" if cur else "created") + f" WLAN {w['name']!r}"

    def _ap_for(self, spec):
        mac = spec["radio_id"].partition("|")[0]
        d = next((x for x in self.snapshot()["devs"] if str(x.get("mac", "")).lower() == mac.lower()), None)
        if not d:
            raise DriverError("access point not found on the controller")
        return d

    def wifi_plan_radio(self, spec):
        d = self._ap_for(spec)
        new = unifi_radio_table(d, spec)
        radio = spec["radio_id"].partition("|")[2]
        old = next(r for r in d["radio_table"] if r.get("radio") == radio)
        cur = next(r for r in new if r.get("radio") == radio)
        diff = {k: f"{old.get(k)} -> {v}" for k, v in cur.items() if old.get(k) != v}
        return [f"AP {d.get('name') or d.get('mac')} radio {BAND.get(radio, radio)}: " + (json.dumps(diff) if diff else "no change"),
                "the AP re-provisions its radio; clients on it reconnect"]

    def wifi_set_radio(self, spec):
        d = self._ap_for(spec)
        table = unifi_radio_table(d, spec)
        s = self._s()
        url = f"{self.base}{self.prefix}/api/s/{self.vars.get('site', 'default')}/rest/device/{d['_id']}"
        r = s.put(url, json={"radio_table": table}, timeout=20)
        if r.status_code in (401, 403):
            s = self._s(fresh=True)
            r = s.put(url, json={"radio_table": table}, timeout=20)
        if r.status_code != 200:
            raise DriverError(f"UniFi refused the radio change (HTTP {r.status_code}): {r.text[:200]}")
        with _lock:
            _SNAPS.pop((self.host, self.vars.get("site", "default")), None)
        return "radio updated"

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

    def _health(self):
        try:
            return self._get(self._s(), "stat/health")
        except DriverError:
            return []

    def _gateway(self):
        return find_gateway(self._devices(), self.host)         # the per-poll cached device list: no extra API call

    def interfaces(self):
        """The ports of the gateway this controller runs on (a UDM / UDM Pro): LAN ports, SFP+ and the WAN ports."""
        gw = self._gateway()
        if not gw:
            return []                       # software controller with no UniFi gateway: nothing to list, nothing wrong
        return port_rows(gw, wan_labels(gw, self._health()))

    def wan(self):
        gw = self._gateway()
        if not gw:
            return {"gateway": None, "model": "", "wans": []}
        return {"gateway": gw.get("name") or gw.get("mac"), "model": gw.get("model", ""), "wans": wan_list(gw, self._health())}

    def extra_checks(self):
        out = [(f"unifi:{d['mac']}", d["state"] == 1,
                f"UniFi device {d['name']} ({d['model']}) is {'connected' if d['state'] == 1 else 'NOT connected'}")
               for d in self.inventory()]
        gw = self._gateway()
        for w in wan_list(gw) if gw else []:
            cfg = gw.get({"WAN": "wan1", "WAN2": "wan2", "WAN3": "wan3"}.get(w["name"], ""), {})
            if cfg.get("enable", True):
                out.append((f"wan:{w['name']}", w["up"], f"UniFi {w['name']} on {gw.get('name') or 'gateway'} is {'up' if w['up'] else 'DOWN'}"))
        return out

    def get_config(self):
        return json.dumps(self._get(self._s(), "rest/setting"), indent=2, sort_keys=True) + "\n"
