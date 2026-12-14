"""Driver contract. Subclass Driver, set the class attributes, override what the platform supports,
and decorate with @register (from nethub.drivers). That is all a plugin needs."""
import re

from .. import snmp


class DriverError(Exception):
    pass


class Driver:
    key = "base"
    vendor = "Generic"
    label = "Base"
    notes = ""
    capabilities = set()      # subset of: snmp, interfaces, backup, push, inventory, vlans, clients, snmp_setup, lldp_setup
    hints = ()                # lowercase substrings of sysDescr used for auto-detect
    obj_id_prefix = ""        # sysObjectID enterprise prefix (without leading dot)

    def __init__(self, device, cred=None, settings=None):
        self.dev = device
        self.cred = cred or {}
        self.settings = settings or {}
        self.vars = device.get("vars") or {}

    # --- discovery -------------------------------------------------------
    @classmethod
    def matches(cls, sysdescr, sysobjid=""):
        d = sysdescr.lower()
        if cls.obj_id_prefix and sysobjid.lstrip(".").startswith(cls.obj_id_prefix):
            return True
        return any(h in d for h in cls.hints)

    def caps(self):
        """Capabilities for this particular device (may depend on credentials)."""
        return set(self.capabilities)

    # --- helpers ---------------------------------------------------------
    @property
    def host(self):
        return self.dev["host"]

    def opt(self, name, default=None):
        """Per-device override: device vars key 'cli_<name>' / '<name>' wins over class default."""
        for k in (f"cli_{name}", name):
            if k in self.vars:
                return self.vars[k]
        return default

    def has_snmp(self):
        return bool(self.cred.get("community") or self.cred.get("snmp_user"))

    # --- operations (override as needed) ---------------------------------
    def identify(self):
        """Return dict: sysdescr, uptime_s, firmware, model (any subset)."""
        if self.has_snmp():
            return snmp.identity(self.cred, self.host, self.settings.get("snmp_timeout", 3))
        return {}

    def interfaces(self):
        if not self.has_snmp():
            raise DriverError("no SNMP credentials: interface stats unavailable")
        return snmp.interfaces(self.cred, self.host, self.settings.get("snmp_timeout", 3))

    def vlans(self):
        """[{vlan_id, name, tagged:[...], untagged:[...]}]; None = not available for this device."""
        if not self.has_snmp():
            return None
        return snmp.vlans(self.cred, self.host, self.settings.get("snmp_timeout", 3) * 2)

    def neighbors(self):
        """LLDP/CDP neighbours: [{port, proto, name, remote_port, descr, chassis}]. None = needs SNMP credentials."""
        if not self.has_snmp():
            return None
        return snmp.neighbors(self.cred, self.host, self.settings.get("snmp_timeout", 3))

    def clients(self):
        """Connected clients: [{mac, kind: wired|wireless|arp, ip?, hostname?, port?, vlan?, ssid?, signal?}].
        None = not available for this device."""
        if not self.has_snmp():
            return None
        t, out, errs = self.settings.get("snmp_timeout", 3) * 2, [], []
        for kind, fn in (("wired", snmp.fdb), ("arp", snmp.arp)):
            try:
                out += [dict(r, kind=kind) for r in fn(self.cred, self.host, t)]
            except snmp.SnmpError as e:
                errs.append(str(e))
        if errs and not out:
            raise DriverError("; ".join(errs))
        return out

    def snmp_plan(self, spec):
        """Lines (or steps) that enable SNMP on the device. `spec` is the validated dict from nethub.adopt
        (version, community | user/auth_pass/priv_pass, location, contact). Secrets may be masked for display."""
        raise DriverError(f"{self.label}: enabling SNMP automatically is not supported - configure it on the device "
                          "and assign an SNMP credential")

    def snmp_apply(self, spec, save=True):
        return self.push(self.snmp_plan(spec), save=save)

    def lldp_plan(self, enable=True):
        """Config lines that switch LLDP on (or off) globally, for the dry-run preview. Raise DriverError if unsupported."""
        raise DriverError(f"{self.label}: pushing LLDP settings is not supported")

    def lldp_apply(self, enable=True, save=True):
        return self.push(self.lldp_plan(enable), save=save)

    def feature_support(self, key):
        """'builtin' (known command), 'override' (device var) or 'none' for the simple Configure-tab features (hostname, ntp, syslog)."""
        return "none"

    def feature_lines(self, key, value, mode="set"):
        """Config lines for one simple feature. `value` is already validated by nethub.features. Raise DriverError if unsupported."""
        raise DriverError(f"{self.label}: no command is known for '{key}'")

    def get_config(self):
        raise DriverError(f"{self.label}: config backup not supported")

    def push(self, lines, save=True):
        raise DriverError(f"{self.label}: config push not supported")

    def inventory(self):
        raise DriverError(f"{self.label}: inventory not supported")

    def check(self):
        """Optional custom reachability test. Return (up, latency_ms) or None to use ICMP/SNMP/TCP."""
        return None

    # --- WiFi (capability "wifi"). Normalised shapes:
    #   ssid  {id, name, enabled, security: open|wpa2|wpa3|wpa2/wpa3|other, vlan, network, hidden, bands:[...], editable}
    #   radio {id, label, band, channel, width, txpower}
    def wifi(self):
        raise DriverError(f"{self.label}: WiFi management is not supported")

    def wifi_plan_ssid(self, spec):
        raise DriverError(f"{self.label}: WiFi management is not supported")

    def wifi_set_ssid(self, spec):
        raise DriverError(f"{self.label}: WiFi management is not supported")

    def wifi_plan_radio(self, spec):
        raise DriverError(f"{self.label}: WiFi management is not supported")

    def wifi_set_radio(self, spec):
        raise DriverError(f"{self.label}: WiFi management is not supported")

    def vlan_rename_lines(self, vid, name):
        """Config lines that rename one VLAN, for the dry-run preview. Raise DriverError if unsupported."""
        raise DriverError(f"{self.label}: renaming VLANs is not supported")

    def vlan_rename(self, vid, name):
        raise DriverError(f"{self.label}: renaming VLANs is not supported")

    def extra_checks(self):
        """Optional list of (key, ok, message) for vendor-specific health, evaluated each poll."""
        return []

    # --- config text hygiene --------------------------------------------
    volatile = ()

    def normalize(self, text):
        pats = [re.compile(p) for p in self.volatile]
        out = [ln.rstrip() for ln in text.replace("\r", "").split("\n")
               if not any(p.search(ln) for p in pats)]
        return "\n".join(out).strip() + "\n"
