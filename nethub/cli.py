"""Admin CLI:  python -m nethub.cli <init-db|create-user|set-password|seed-demo|add-sample-templates>"""
import argparse
import getpass
import json
import secrets
import sys
import time

from werkzeug.security import generate_password_hash

from . import db, drivers

SAMPLES = [
    ("NTP servers (Cisco-style)", "cisco_ios", "Set NTP servers on IOS/Delta/Quanta/Netgear CLIs",
     "{% for s in ntp_servers %}\nntp server {{ s }}\n{% endfor %}"),
    ("SNMP read-only community (Cisco-style)", "cisco_ios", "Standard monitoring access",
     "snmp-server community {{ snmp_ro }} RO\nsnmp-server location {{ device.site }}"),
    ("Create VLAN (Cisco-style)", "cisco_ios", "Needs variables vlan_id and vlan_name (pass them as extra variables)",
     "vlan {{ vlan_id }}\nname {{ vlan_name }}"),
    ("EdgeOS: SNMP community + location", "ubiquiti_edgeos", "Needs variable snmp_ro",
     "set service snmp community {{ snmp_ro }} authorization ro\nset service snmp location '{{ device.site }}'"),
    ("OpenWrt: system hostname + NTP", "openwrt_ssh", "uci batch lines",
     "set system.@system[0].hostname='{{ device.name }}'\n{% for s in ntp_servers %}\nadd_list system.ntp.server='{{ s }}'\n{% endfor %}"),
    ("EdgeOS: NTP servers", "ubiquiti_edgeos", "set lines run inside configure mode",
     "{% for s in ntp_servers %}\nset system ntp server {{ s }}\n{% endfor %}"),
]


def add_user(username, password, role="admin"):
    db.ex("INSERT INTO users(username,pw_hash,role,created) VALUES(?,?,?,?) ON CONFLICT(username) DO UPDATE SET "
          "pw_hash=excluded.pw_hash, role=excluded.role", (username, generate_password_hash(password), role, time.time()))


def seed_samples():
    for n, drv, desc, body in SAMPLES:
        db.ex("INSERT OR IGNORE INTO templates(name,driver,description,body) VALUES(?,?,?,?)", (n, drv, desc, body))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nethub")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("init-db")
    for n in ("create-user", "set-password"):
        p = sp.add_parser(n)
        p.add_argument("username")
        p.add_argument("--password")
        p.add_argument("--role", default="admin")
        p.add_argument("--random", action="store_true", help="generate and print a password")
    sp.add_parser("has-users")
    bk = sp.add_parser("backup-db")
    bk.add_argument("--keep", type=int, default=14)
    sp.add_parser("seed-demo")
    sp.add_parser("add-sample-templates")
    a = ap.parse_args(argv)
    db.init()
    drivers.load_all()
    if a.cmd == "init-db":
        print("database ready")
    elif a.cmd in ("create-user", "set-password"):
        pw = secrets.token_urlsafe(14) if a.random else (a.password or getpass.getpass("Password: "))
        if len(pw) < 10:
            sys.exit("password must be at least 10 characters")
        add_user(a.username, pw, a.role)
        print(f"user {a.username} saved" + (f"\npassword: {pw}" if a.random else ""))
    elif a.cmd == "has-users":
        sys.exit(0 if db.one("SELECT 1 x FROM users LIMIT 1") else 1)
    elif a.cmd == "backup-db":
        import sqlite3
        from pathlib import Path
        from . import config
        d = Path(config.DATA_DIR) / "backups"
        d.mkdir(parents=True, exist_ok=True)
        dst = d / time.strftime("nethub-%Y%m%d-%H%M%S.db")
        out = sqlite3.connect(dst)
        db.conn().backup(out)
        out.close()
        for old in sorted(d.glob("nethub-*.db"))[:-a.keep]:
            old.unlink()
        print("backup written:", dst)
    elif a.cmd == "add-sample-templates":
        seed_samples()
        print("sample templates added")
    elif a.cmd == "seed-demo":
        seed_samples()
        g = db.ex("INSERT OR IGNORE INTO groups(name,vars) VALUES('demo', ?)", (json.dumps({"ntp_servers": ["10.0.0.1", "10.0.0.2"], "snmp_ro": "demo"}),))
        gid = db.one("SELECT id FROM groups WHERE name='demo'")["id"]
        names = [("core-sw1", "Cisco"), ("core-sw2", "Cisco"), ("dist-delta1", "Delta"), ("dist-quanta1", "Quanta"),
                 ("access-netgear1", "Netgear"), ("edge-ubnt1", "Ubiquiti"), ("ap-openwrt1", "OpenWrt"), ("lab-switch-down", "Netgear")]
        for n, v in names:
            db.ex("INSERT OR IGNORE INTO devices(name,host,vendor,driver,group_id,site,created) VALUES(?,?,?,?,?,?,?)",
                  (n, "192.0.2." + str(10 + names.index((n, v))), v, "demo", gid, "HQ", time.time()))
        print("demo devices added (driver 'demo': simulated)")


if __name__ == "__main__":
    main()
