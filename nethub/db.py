"""Thin sqlite layer. WAL mode, one connection per thread, JSON-friendly rows."""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
  pw_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'admin', created REAL);
CREATE TABLE IF NOT EXISTS login_attempts(ts REAL NOT NULL, ip TEXT, username TEXT);
CREATE INDEX IF NOT EXISTS idx_login_attempts ON login_attempts(ts);
CREATE TABLE IF NOT EXISTS api_tokens(id INTEGER PRIMARY KEY, name TEXT, token_hash TEXT UNIQUE,
  role TEXT DEFAULT 'viewer', created REAL, last_used REAL);
CREATE TABLE IF NOT EXISTS credentials(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, data_enc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, vars TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS devices(
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, host TEXT NOT NULL, vendor TEXT, model TEXT,
  driver TEXT NOT NULL DEFAULT 'generic',
  cred_id INTEGER REFERENCES credentials(id) ON DELETE SET NULL,
  group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL,
  site TEXT DEFAULT '', tags TEXT DEFAULT '', vars TEXT DEFAULT '{}', enabled INTEGER DEFAULT 1,
  status TEXT DEFAULT 'unknown', fail_count INTEGER DEFAULT 0, last_seen REAL, last_poll REAL,
  latency_ms REAL, sysdescr TEXT, firmware TEXT, uptime_s INTEGER, last_error TEXT,
  in_bps REAL DEFAULT 0, out_bps REAL DEFAULT 0, err_delta INTEGER DEFAULT 0,
  poll_interval INTEGER, last_backup REAL, created REAL);
CREATE INDEX IF NOT EXISTS idx_dev_status ON devices(status);
CREATE TABLE IF NOT EXISTS interfaces(
  device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE, ifindex INTEGER NOT NULL,
  name TEXT, alias TEXT, admin INTEGER, oper INTEGER, speed_mbps INTEGER,
  in_octets INTEGER, out_octets INTEGER, in_errors INTEGER, out_errors INTEGER,
  in_discards INTEGER, out_discards INTEGER, in_bps REAL DEFAULT 0, out_bps REAL DEFAULT 0,
  err_delta INTEGER DEFAULT 0, err_total INTEGER DEFAULT 0, updated REAL, PRIMARY KEY(device_id, ifindex));
CREATE TABLE IF NOT EXISTS metrics(ts REAL NOT NULL, device_id INTEGER NOT NULL
  REFERENCES devices(id) ON DELETE CASCADE, key TEXT NOT NULL, value REAL);
CREATE INDEX IF NOT EXISTS idx_metrics ON metrics(device_id, key, ts);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL NOT NULL,
  device_id INTEGER REFERENCES devices(id) ON DELETE CASCADE, severity TEXT, kind TEXT,
  message TEXT, acked INTEGER DEFAULT 0, dedup TEXT);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_dedup ON events(dedup, ts);
CREATE TABLE IF NOT EXISTS templates(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, driver TEXT DEFAULT '',
  description TEXT DEFAULT '', body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS backups(id INTEGER PRIMARY KEY, device_id INTEGER NOT NULL
  REFERENCES devices(id) ON DELETE CASCADE, ts REAL, sha TEXT, content TEXT);
CREATE INDEX IF NOT EXISTS idx_backups ON backups(device_id, ts);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, ts REAL, device_id INTEGER
  REFERENCES devices(id) ON DELETE CASCADE, template_id INTEGER, user TEXT, dry_run INTEGER,
  status TEXT, rendered TEXT, output TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS vlans(device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE, vlan_id INTEGER NOT NULL,
  name TEXT, tagged TEXT DEFAULT '[]', untagged TEXT DEFAULT '[]', updated REAL, PRIMARY KEY(device_id, vlan_id));
CREATE TABLE IF NOT EXISTS clients(device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE, mac TEXT NOT NULL,
  kind TEXT NOT NULL, ip TEXT, hostname TEXT, port TEXT, vlan INTEGER, ssid TEXT, signal INTEGER,
  first_seen REAL, last_seen REAL, PRIMARY KEY(device_id, mac, kind));
CREATE INDEX IF NOT EXISTS idx_clients_mac ON clients(mac);
CREATE TABLE IF NOT EXISTS guests(device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE, vmid INTEGER NOT NULL, name TEXT, type TEXT, node TEXT,
  status TEXT, cpus INTEGER, cpu_pct REAL, mem INTEGER, maxmem INTEGER, disk INTEGER, uptime_s INTEGER, tags TEXT, nics TEXT, updated REAL, PRIMARY KEY(device_id, vmid));
CREATE TABLE IF NOT EXISTS neighbors(device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE, port TEXT NOT NULL, proto TEXT,
  remote_name TEXT, remote_port TEXT, remote_descr TEXT, remote_chassis TEXT, updated REAL);
CREATE INDEX IF NOT EXISTS idx_neighbors_dev ON neighbors(device_id);
CREATE TABLE IF NOT EXISTS client_flags(mac TEXT PRIMARY KEY, infra INTEGER NOT NULL, ts REAL);
CREATE TABLE IF NOT EXISTS collect_state(device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE, kind TEXT NOT NULL,
  ts REAL, ok INTEGER, error TEXT, count INTEGER, PRIMARY KEY(device_id, kind));
CREATE TABLE IF NOT EXISTS snmp_state(device_id INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE, ts REAL, ok INTEGER,
  sysname TEXT, location TEXT, contact TEXT, descr TEXT, error TEXT);
"""

_local = threading.local()


def conn():
    c = getattr(_local, "c", None)
    if c is None or getattr(_local, "path", None) != config.DB_PATH:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=None, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA busy_timeout=30000")
        _local.c, _local.path = c, config.DB_PATH
    return c


def init():
    conn().executescript(SCHEMA)


def q(sql, args=()):
    return [dict(r) for r in conn().execute(sql, args).fetchall()]


def one(sql, args=()):
    r = conn().execute(sql, args).fetchone()
    return dict(r) if r else None


def ex(sql, args=()):
    return conn().execute(sql, args).lastrowid


@contextmanager
def tx():
    c = conn()
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise


# ---- settings -------------------------------------------------------------
def get_settings():
    s = dict(config.DEFAULT_SETTINGS)
    for r in q("SELECT key, value FROM settings"):
        if r["key"] in s:
            try:
                s[r["key"]] = json.loads(r["value"])
            except ValueError:
                pass
    return s


def set_settings(d):
    for k, v in d.items():
        if k in config.DEFAULT_SETTINGS:
            ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (k, json.dumps(type(config.DEFAULT_SETTINGS[k])(v))))


# ---- events ---------------------------------------------------------------
def add_event(device_id, severity, kind, message, dedup=None, cooldown=None):
    """Insert an event unless an identical dedup key fired within the cooldown window."""
    now = time.time()
    if dedup:
        cd = cooldown if cooldown is not None else get_settings()["event_cooldown"]
        if one("SELECT 1 x FROM events WHERE dedup=? AND ts>?", (dedup, now - cd)):
            return None
    eid = ex("INSERT INTO events(ts,device_id,severity,kind,message,dedup) VALUES(?,?,?,?,?,?)",
             (now, device_id, severity, kind, message, dedup))
    try:
        from . import notify                       # relay to Matrix if configured; never blocks or raises
        notify.event_created(severity, kind, message)
    except Exception:
        pass
    return eid
