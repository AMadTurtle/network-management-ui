"""Simulated device for demos and tests (no network access needed)."""
import hashlib
import random
import time

from . import register
from .base import Driver, DriverError


@register
class Demo(Driver):
    key, vendor, label = "demo", "Demo", "Simulated device"
    notes = "Generates fake counters, errors and a fake config. Safe for trying out the panel."
    capabilities = {"snmp", "interfaces", "backup", "push", "vlans", "clients", "snmp_setup"}
    _cfg = {}

    def _rng(self):
        return random.Random(int(time.time() // 30) * 1000 + self.dev["id"])

    def check(self):
        return ("down" not in self.dev["name"], None if "down" in self.dev["name"] else 1 + self.dev["id"] % 7)

    def identify(self):
        return {"sysdescr": f"Demo switch {self.dev['name']}", "firmware": "1.0.0", "model": "DEMO-24",
                "uptime_s": int(time.time()) % 900000, "sysname": self.dev["name"],
                "location": self.dev.get("site") or "", "contact": "netops@example.invalid"}

    def interfaces(self):
        if "down" in self.dev["name"]:
            raise DriverError("simulated SNMP timeout")
        r, t, rows = self._rng(), time.time(), []
        for i in range(1, 9):
            base = int(t * 125000 * (i % 4 + 1))
            bad = (i == 3 and self.dev["id"] % 2 == 0)
            rows.append({"ifindex": i, "name": f"Gi1/0/{i}", "alias": "uplink" if i == 1 else "", "admin": 1,
                         "oper": 2 if i == 7 else 1, "speed_mbps": 1000,
                         "in_octets": base + r.randint(0, 5000), "out_octets": base // 2,
                         "in_errors": int(t / 30) * (40 if bad else 0), "out_errors": 0,
                         "in_discards": 0, "out_discards": 0})
        return rows

    def vlans(self):
        i = self.dev["id"]
        return [{"vlan_id": 1, "name": "default", "untagged": ["Gi1/0/5", "Gi1/0/6"], "tagged": []},
                {"vlan_id": 10, "name": "users", "untagged": ["Gi1/0/2", "Gi1/0/3", "Gi1/0/4"], "tagged": ["Gi1/0/1"]},
                {"vlan_id": 20, "name": "voice", "untagged": [], "tagged": ["Gi1/0/1", "Gi1/0/2"]},
                {"vlan_id": 30, "name": "servers" if i % 2 else "srv", "untagged": ["Gi1/0/8"], "tagged": ["Gi1/0/1"]}]

    def clients(self):
        i, rows = self.dev["id"], []
        for n in range(1, 7):
            mac = "00:1a:2b:%02x:%02x:%02x" % (i, n, n * 7)
            rows.append({"mac": mac, "kind": "wired", "port": f"Gi1/0/{n + 1}", "vlan": 10 if n < 5 else 20,
                         "ip": f"10.10.{i}.{20 + n}", "hostname": f"host-{i}-{n}"})
        rows.append({"mac": "de:ad:be:ef:00:01", "kind": "wired", "port": "Gi1/0/1", "vlan": 10})
        return rows

    def vlan_rename_lines(self, vid, name):
        return [f"vlan {vid}", f"name {name}"]

    snmp_on = {}                         # device id -> community, for tests and demos

    def snmp_plan(self, spec):
        if "nosnmp" in self.dev["name"]:
            return super().snmp_plan(spec)
        return [f"snmp-server community {spec.get('community', spec.get('user'))} ro"] + \
               ([f"snmp-server location {spec['location']}"] if spec.get("location") else [])

    def snmp_apply(self, spec, save=True):
        Demo.snmp_on[self.dev["id"]] = spec.get("community") or spec.get("user")
        return "applied (simulated)"

    def get_config(self):
        d = Demo._cfg.get(self.dev["id"])
        return d or (f"hostname {self.dev['name']}\n!\ninterface Gi1/0/1\n description uplink\n"
                     f"!\nntp server 10.0.0.1\nsnmp-server community ******** RO\n")

    def push(self, lines, save=True):
        Demo._cfg[self.dev["id"]] = self.get_config() + "\n".join(lines) + "\n"
        return "applied (simulated): " + str(len(lines)) + " lines"
