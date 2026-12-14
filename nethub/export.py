"""Export SNMP configuration for NetBox (no native SNMP fields there, so it uses custom fields on dcim.device).

Formats: netbox-devices (devices CSV with cf_snmp_* columns), netbox-fields (custom-field definitions CSV, import first),
json (everything, for scripts / the NetBox API). Secrets (community, v3 passphrases) are left out unless asked for."""
import csv
import io
import json
import re

from . import core, db

FIELDS = [  # (custom field name, label, secret)
    ("snmp_version", "SNMP version", False), ("snmp_community", "SNMP community", True), ("snmp_port", "SNMP port", False),
    ("snmp_user", "SNMPv3 user", False), ("snmp_level", "SNMPv3 security level", False),
    ("snmp_auth_proto", "SNMPv3 auth protocol", False), ("snmp_auth_pass", "SNMPv3 auth passphrase", True),
    ("snmp_priv_proto", "SNMPv3 privacy protocol", False), ("snmp_priv_pass", "SNMPv3 privacy passphrase", True),
    ("snmp_location", "SNMP location", False), ("snmp_contact", "SNMP contact", False), ("snmp_sysname", "SNMP sysName", False),
]
SECRET = {n for n, _, s in FIELDS if s}
_SLUG = re.compile(r"^[A-Za-z0-9 ._-]{1,100}$")


def safe(v):
    """Neutralise spreadsheet formula injection (=, +, -, @, tab, CR at the start of a cell)."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def collect_rows(include_secrets=False, only_snmp=True):
    out = []
    for d in db.q("SELECT d.*, s.sysname, s.location, s.contact FROM devices d LEFT JOIN snmp_state s ON s.device_id=d.id ORDER BY d.name COLLATE NOCASE"):
        c = core.load_cred(d["cred_id"])
        has = bool(c.get("community") or c.get("snmp_user"))
        if only_snmp and not has:
            continue
        v3 = str(c.get("snmp_version", "2c")) == "3"
        row = {"name": d["name"], "host": d["host"], "site": d.get("site") or "", "model": d.get("model") or "", "vendor": d.get("vendor") or "",
               "status": d.get("status") or "", "snmp_version": str(c.get("snmp_version", "2c")) if has else "",
               "snmp_port": c.get("snmp_port") or (161 if has else ""), "snmp_user": c.get("snmp_user", "") if v3 else "",
               "snmp_level": c.get("snmp_level", "") if v3 else "", "snmp_auth_proto": c.get("snmp_auth_proto", "") if v3 else "",
               "snmp_priv_proto": c.get("snmp_priv_proto", "") if v3 else "", "snmp_location": d.get("location") or "",
               "snmp_contact": d.get("contact") or "", "snmp_sysname": d.get("sysname") or ""}
        if include_secrets:
            row["snmp_community"] = c.get("community", "") if not v3 else ""
            row["snmp_auth_pass"] = c.get("snmp_auth_pass", "") if v3 else ""
            row["snmp_priv_pass"] = c.get("snmp_priv_pass", "") if v3 else ""
        out.append(row)
    return out


def _csv(header, rows):
    b = io.StringIO()
    w = csv.writer(b, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow([safe(x) for x in r])
    return b.getvalue()


def netbox_fields(netbox="4", include_secrets=False):
    key = "object_types" if str(netbox).startswith("4") else "content_types"
    return _csv(["name", "label", "type", key, "group_name", "description"],
                [[n, l, "text", "dcim.device", "SNMP", "Exported from NetHub"] for n, l, s in FIELDS if include_secrets or not s])


def netbox_devices(rows, include_secrets=False, role="network-device", device_type="", site=""):
    """Devices CSV. NetBox requires name, role, device_type, site and status; the values given here (or the device's own
    site/model) are used, and must already exist in NetBox (slug or name)."""
    for k, v in (("role", role), ("device_type", device_type), ("site", site)):
        if v and not _SLUG.match(v):
            raise ValueError(f"invalid {k}")
    names = [n for n, _, s in FIELDS if include_secrets or not s]
    header = ["name", "role", "device_type", "site", "status", "primary_ip4", "comments"] + [f"cf_{n}" for n in names]
    out = []
    for r in rows:
        ip = r["host"] if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", r["host"] or "") else ""
        out.append([r["name"], role, r["model"] or device_type or "unknown", r["site"] or site or "unknown", "active" if r["status"] != "down" else "offline",
                    (ip + "/32") if ip else "", "Imported from NetHub"] + [r.get(n, "") for n in names])
    return _csv(header, out)


def build(fmt, include_secrets=False, only_snmp=True, netbox="4", role="network-device", device_type="", site=""):
    """-> (text, filename, mimetype)"""
    if fmt == "netbox-fields":
        return netbox_fields(netbox, include_secrets), "netbox-custom-fields.csv", "text/csv"
    rows = collect_rows(include_secrets, only_snmp)
    if fmt == "netbox-devices":
        return netbox_devices(rows, include_secrets, role, device_type, site), "netbox-devices-snmp.csv", "text/csv"
    if fmt == "json":
        return json.dumps({"devices": rows, "secrets_included": include_secrets}, indent=2), "nethub-snmp.json", "application/json"
    raise ValueError("format must be netbox-devices, netbox-fields or json")
