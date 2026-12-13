"""Shared logic used by both the web app and the poller."""
import hashlib
import json
import re
import shutil
import socket
import subprocess
import time

from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment

from . import crypto, db, drivers


def device_row(d):
    d["vars"] = json.loads(d.get("vars") or "{}")
    return d


def load_device(dev_id):
    d = db.one("SELECT * FROM devices WHERE id=?", (dev_id,))
    return device_row(d) if d else None


def load_cred(cred_id):
    if not cred_id:
        return {}
    r = db.one("SELECT data_enc FROM credentials WHERE id=?", (cred_id,))
    return crypto.dec(r["data_enc"]) if r else {}


def make_driver(dev, settings=None):
    return drivers.get(dev["driver"])(dev, load_cred(dev.get("cred_id")), settings or db.get_settings())


# ---- reachability -----------------------------------------------------------
def ping(host, timeout=2):
    exe = shutil.which("ping")
    if not exe:
        return None
    try:
        p = subprocess.run([exe, "-c", "1", "-W", str(timeout), host], capture_output=True, text=True,
                           timeout=timeout + 3)
    except subprocess.TimeoutExpired:
        return None
    m = re.search(r"time[=<]([\d.]+)", p.stdout)
    return float(m.group(1)) if p.returncode == 0 and m else None


def tcp_check(host, ports=(22, 443, 80, 23), timeout=2):
    for port in ports:
        t0 = time.time()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return (time.time() - t0) * 1000
        except OSError as e:
            if getattr(e, "errno", None) in (111, 61):   # refused => host is alive
                return (time.time() - t0) * 1000
    return None


def reachable(dev, drv):
    """Return (up, latency_ms). Order: ICMP, SNMP, TCP. Override with device var check=icmp|tcp|snmp."""
    custom = drv.check()
    if custom is not None:
        return custom
    mode = dev["vars"].get("check", "auto")
    if mode in ("auto", "icmp"):
        ms = ping(dev["host"])
        if ms is not None:
            return True, ms
    if mode in ("auto", "snmp") and drv.has_snmp():
        try:
            t0 = time.time()
            from . import snmp
            snmp.get(drv.cred, dev["host"], [snmp.SYSUPTIME], drv.settings.get("snmp_timeout", 3))
            return True, (time.time() - t0) * 1000
        except Exception:
            pass
    if mode in ("auto", "tcp"):
        ms = tcp_check(dev["host"], tuple(dev["vars"].get("tcp_ports", (22, 443, 80, 23))))
        if ms is not None:
            return True, ms
    return False, None


# ---- templates --------------------------------------------------------------
_env = SandboxedEnvironment(undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)


def render(body, dev, extra=None):
    grp = {}
    if dev.get("group_id"):
        g = db.one("SELECT vars FROM groups WHERE id=?", (dev["group_id"],))
        grp = json.loads(g["vars"] or "{}") if g else {}
    ctx = {}
    ctx.update(grp)
    ctx.update(dev.get("vars") or {})
    ctx.update(extra or {})
    ctx["device"] = {k: dev.get(k) for k in ("name", "host", "site", "vendor", "model", "driver", "tags")}
    try:
        text = _env.from_string(body).render(**ctx)
    except Exception as e:
        raise ValueError(f"template error: {e}")
    return [l for l in text.splitlines() if l.strip()]


# ---- backups ----------------------------------------------------------------
def store_backup(dev_id, text):
    """Store only when content changed. Returns (changed, backup_id)."""
    sha = hashlib.sha256(text.encode()).hexdigest()
    last = db.one("SELECT id, sha FROM backups WHERE device_id=? ORDER BY ts DESC, id DESC LIMIT 1", (dev_id,))
    db.ex("UPDATE devices SET last_backup=? WHERE id=?", (time.time(), dev_id))
    if last and last["sha"] == sha:
        return False, last["id"]
    bid = db.ex("INSERT INTO backups(device_id,ts,sha,content) VALUES(?,?,?,?)", (dev_id, time.time(), sha, text))
    if last:
        db.add_event(dev_id, "info", "config_changed", "Running configuration changed", dedup=None)
    return True, bid


def backup_device(dev):
    drv = make_driver(dev)
    if "backup" not in drv.caps():
        raise drivers.DriverError("backup not supported for this device/driver")
    return store_backup(dev["id"], drv.get_config())
