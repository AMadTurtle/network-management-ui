"""APC (Schneider Electric) UPS with a Network Management Card, over SNMP (PowerNet-MIB, enterprise 318). Read-only.
Shows model / firmware / battery / runtime / load in the device description and raises alerts for: running on battery, low battery,
battery needs replacing, little runtime left, high load. Other APC gear (PDUs, cooling) is still monitored through the generic
interface data; their outlet/phase readings are not read."""
from .. import snmp
from . import register
from .base import Driver, DriverError

B = "1.3.6.1.4.1.318.1.1.1"
OID = {
    "model": f"{B}.1.1.1.0", "name": f"{B}.1.1.2.0", "firmware": f"{B}.1.2.1.0", "serial": f"{B}.1.2.3.0",
    "battery_status": f"{B}.2.1.1.0", "capacity": f"{B}.2.2.1.0", "temp": f"{B}.2.2.2.0", "runtime": f"{B}.2.2.3.0",
    "replace": f"{B}.2.2.4.0", "output_status": f"{B}.4.1.1.0", "load": f"{B}.4.2.3.0",
    "in_voltage": f"{B}.3.2.1.0", "out_voltage": f"{B}.4.2.1.0",
}
OUTPUT = {1: "unknown", 2: "on line", 3: "ON BATTERY", 4: "on smart boost", 5: "timed sleeping", 6: "software bypass", 7: "OFF", 8: "rebooting",
          9: "switched bypass", 10: "hardware failure bypass", 11: "sleeping until power returns", 12: "on smart trim"}


def _n(v):
    try:
        return int(snmp._int(v, None)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def parse_status(raw):
    """Normalise a PowerNet-MIB reply into numbers. Runtime is TimeTicks (1/100 s) -> minutes."""
    g = lambda k: raw.get(OID[k])
    rt = _n(g("runtime"))
    return {"model": (g("model") or "").strip(), "name": (g("name") or "").strip(), "firmware": (g("firmware") or "").strip(), "serial": (g("serial") or "").strip(),
            "battery_status": _n(g("battery_status")), "capacity": _n(g("capacity")), "temp": _n(g("temp")),
            "runtime_min": None if rt is None else rt // 6000, "replace": _n(g("replace")), "output": _n(g("output_status")),
            "load": _n(g("load")), "in_voltage": _n(g("in_voltage")), "out_voltage": _n(g("out_voltage"))}


def summary(s):
    parts = [f"APC {s['model']}".strip()]
    if s["output"]:
        parts.append(OUTPUT.get(s["output"], f"state {s['output']}"))
    if s["capacity"] is not None:
        parts.append(f"battery {s['capacity']}%")
    if s["runtime_min"] is not None:
        parts.append(f"runtime {s['runtime_min']} min")
    if s["load"] is not None:
        parts.append(f"load {s['load']}%")
    return " · ".join(parts)


def evaluate(s, load_warn=80, runtime_warn=10, capacity_warn=50):
    """-> [(key, ok, message)]"""
    out = []
    if s["output"] is not None:
        on_batt = s["output"] == 3
        out.append(("apc-battery-power", not on_batt, "APC UPS is running ON BATTERY (mains power lost)" +
                    (f", {s['runtime_min']} min left" if s["runtime_min"] is not None else "")))
        out.append(("apc-output-off", s["output"] != 7, "APC UPS output is OFF"))
        out.append(("apc-bypass", s["output"] not in (6, 9, 10), f"APC UPS is in bypass ({OUTPUT.get(s['output'])}): loads are not protected"))
    if s["battery_status"] is not None:
        out.append(("apc-battery-low", s["battery_status"] != 3, "APC UPS battery is LOW"))
    if s["replace"] is not None:
        out.append(("apc-replace-battery", s["replace"] != 2, "APC UPS battery needs replacing"))
    if s["runtime_min"] is not None:
        out.append(("apc-runtime", s["runtime_min"] >= runtime_warn, f"APC UPS runtime is only {s['runtime_min']} min at the current load (alert below {runtime_warn})"))
    if s["capacity"] is not None:
        out.append(("apc-capacity", s["capacity"] >= capacity_warn, f"APC UPS battery charge is {s['capacity']}% (alert below {capacity_warn}%)"))
    if s["load"] is not None:
        out.append(("apc-load", s["load"] < load_warn, f"APC UPS load is {s['load']}% (alert at {load_warn}%)"))
    return out


@register
class Apc(Driver):
    key, vendor, label = "apc", "APC", "APC UPS (Network Management Card, SNMP)"
    notes = ("SNMP only: enable SNMP on the card (web UI -> Configuration -> Network -> SNMPv1/v3; v1 uses community 'public' by default, "
             "change it and allow the NetHub address) and assign an SNMP credential. Optional device vars: apc_load_warn (default 80 %), "
             "apc_runtime_warn (minutes, default 10), apc_capacity_warn (default 50 %). Read-only.")
    hints = ("apc ", "american power conversion", "powernet", "smart-ups", "symmetra", "back-ups")
    obj_id_prefix = "1.3.6.1.4.1.318."
    capabilities = {"snmp", "interfaces"}

    def _status(self):
        if not self.has_snmp():
            raise DriverError("APC: assign an SNMP credential (community) to this device")
        return parse_status(snmp.get(self.cred, self.host, list(OID.values()), self.settings.get("snmp_timeout", 3)))

    def identify(self):
        info = super().identify()
        try:
            s = self._status()
        except (snmp.SnmpError, DriverError):
            return info
        if s["model"] or s["output"]:
            info["sysdescr"] = summary(s)
        if s["firmware"]:
            info["firmware"] = s["firmware"]
        if s["model"]:
            info["model"] = s["model"]
        return info

    def extra_checks(self):
        if not self.has_snmp():
            return []
        try:
            s = self._status()
        except (snmp.SnmpError, DriverError):
            return []
        if not (s["model"] or s["output"] is not None):
            return []                                       # an APC device without UPS objects (PDU, cooling): nothing to evaluate
        num = lambda k, d: int(self.vars.get(k, d)) if str(self.vars.get(k, d)).isdigit() else d
        return evaluate(s, num("apc_load_warn", 80), num("apc_runtime_warn", 10), num("apc_capacity_warn", 50))
