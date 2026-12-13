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


@register
class UnifiController(Driver):
    key, vendor, label = "ubiquiti_unifi", "Ubiquiti", "UniFi Network controller (HTTPS API)"
    notes = ("Host = controller. Credentials need username/password of a LOCAL admin (no SSO/2FA). UniFi OS vs classic is "
             "auto-detected. Optional device vars: site (default 'default'), unifi_os, port, verify_tls. "
             "Tip: set this device's poll interval to 300 s. Config push is intentionally not supported.")
    capabilities = {"backup", "inventory", "clients"}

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
