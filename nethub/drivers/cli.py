"""SSH helpers: an interactive CLI engine (Cisco-like shells) and a plain exec helper (Linux shells)."""
import re
import socket
import time

from .. import config
from .base import Driver, DriverError

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[=>]|\r")
PROMPT = re.compile(r"[\w.\-/:()\[\]@~ ]{1,80}[>#$]\s?$")
MORE = re.compile(r"(--More--|---\(more[^)]*\)---|\(more\)|-- ?More ?--)", re.I)
CONFIRM = re.compile(r"(\(y/n\)|\[y/n\]|\[confirm\]|\(yes/no\))\s*:?\s*$", re.I)
ERRORS = re.compile(r"(% ?(Invalid|Incomplete|Ambiguous|Unknown)|Invalid input|Unrecognized command|"
                    r"Unknown command|Command not found|^Error[: ]|% Error)", re.I | re.M)


def _paramiko():
    try:
        import paramiko
        return paramiko
    except ImportError:
        raise DriverError("python 'paramiko' not installed (pip install paramiko)")


LEGACY_RE = re.compile(r"incompatible ssh peer|unable to negotiate|no acceptable|no matching|negotiation failed", re.I)
_LEGACY_HOSTS = set()      # hosts that needed legacy algorithms once: go straight to legacy next time


def _load_pkey(pm, key_text):
    if not key_text:
        return None
    import io
    for kc in (pm.Ed25519Key, pm.ECDSAKey, pm.RSAKey):
        try:
            return kc.from_private_key(io.StringIO(key_text))
        except Exception:
            continue
    return None


def _widen(t):
    """Let one Transport negotiate the old algorithms that legacy switch firmware still uses
    (ssh-rsa/ssh-dss host keys, SHA-1 key exchange, CBC ciphers, SHA-1/MD5 MACs). Only names the
    installed paramiko actually supports are added."""
    for attr, info, extras in (
            ("_preferred_keys", "_key_info", ("ssh-rsa", "ssh-dss")),
            ("_preferred_kex", "_kex_info", ("diffie-hellman-group-exchange-sha256", "diffie-hellman-group14-sha256",
                                             "diffie-hellman-group14-sha1", "diffie-hellman-group-exchange-sha1",
                                             "diffie-hellman-group1-sha1")),
            ("_preferred_ciphers", "_cipher_info", ("aes128-ctr", "aes256-cbc", "aes128-cbc", "aes192-cbc", "3des-cbc")),
            ("_preferred_macs", "_mac_info", ("hmac-sha2-256", "hmac-sha1", "hmac-md5"))):
        cur = tuple(getattr(t, attr))
        known = getattr(t, info, {})
        setattr(t, attr, cur + tuple(x for x in extras if x in known and x not in cur))


def _tofu(pm, host, port, key, verify):
    """Trust-on-first-use host key check for the manual (legacy) connection path."""
    if not verify:
        return
    name = host if int(port) == 22 else f"[{host}]:{port}"
    hk = pm.HostKeys()
    try:
        hk.load(str(config.KNOWN_HOSTS))
    except OSError:
        pass
    known = hk.lookup(name)
    if known is not None and known.get(key.get_name()) is not None and known[key.get_name()].asbytes() != key.asbytes():
        raise DriverError(f"SSH {host}: host key CHANGED since first connect. If the device was reflashed/replaced, "
                          "remove its line from /var/lib/nethub/known_hosts or turn off Settings -> Polling -> "
                          "'Verify SSH host keys'.")
    if known is None or known.get(key.get_name()) is None:
        hk.add(name, key.get_name(), key)
        try:
            hk.save(str(config.KNOWN_HOSTS))
        except OSError:
            pass


def _legacy_connect(pm, host, port, username, password, pkey, timeout, verify_hostkey):
    sock = socket.create_connection((host, int(port)), timeout=timeout)
    t = pm.Transport(sock)
    try:
        _widen(t)
        t.banner_timeout = timeout
        t.start_client(timeout=timeout)
        _tofu(pm, host, port, t.get_remote_server_key(), verify_hostkey)
        if pkey is not None:
            try:
                t.auth_publickey(username, pkey)
            except pm.AuthenticationException:
                pass
        if not t.is_authenticated():
            if password is None:
                raise pm.AuthenticationException("no password or usable key configured")
            try:
                t.auth_password(username, password)
            except pm.BadAuthenticationType as e:     # many legacy switches only offer keyboard-interactive
                if "keyboard-interactive" not in (e.allowed_types or []):
                    raise
                t.auth_interactive(username, lambda title, instr, prompts: [password for _ in prompts])
        t.set_keepalive(30)
    except BaseException:
        t.close()
        raise
    c = pm.SSHClient()
    c._transport = t              # SSHClient.invoke_shell/exec_command/close only need the transport
    return c


def ssh_client(host, port, username, password=None, key_text=None, timeout=10, verify_hostkey=True, legacy=None):
    """legacy: None = try modern algorithms first and fall back automatically; True = legacy only; False = never."""
    pm = _paramiko()
    pkey = _load_pkey(pm, key_text)
    errs = (pm.AuthenticationException, pm.SSHException, socket.error, EOFError)
    key = (host, int(port))
    if legacy is True or (legacy is None and key in _LEGACY_HOSTS):
        try:
            return _legacy_connect(pm, host, port, username, password, pkey, timeout, verify_hostkey)
        except DriverError:
            raise
        except errs as e:
            raise DriverError(f"SSH {host} (legacy algorithms): {e}")
    c = pm.SSHClient()
    if verify_hostkey:          # trust-on-first-use; a CHANGED key is refused
        try:
            config.KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True)
            config.KNOWN_HOSTS.touch(exist_ok=True)
            c.load_host_keys(str(config.KNOWN_HOSTS))
        except OSError:
            pass
    c.set_missing_host_key_policy(pm.AutoAddPolicy())
    try:
        c.connect(host, port=int(port), username=username, password=password, pkey=pkey, timeout=timeout,
                  banner_timeout=timeout, auth_timeout=timeout, allow_agent=False, look_for_keys=False)
        if verify_hostkey:
            try:
                c.save_host_keys(str(config.KNOWN_HOSTS))
            except OSError:
                pass
        return c
    except pm.BadHostKeyException:
        raise DriverError(f"SSH {host}: host key CHANGED since first connect. If the device was reflashed/replaced, "
                          "remove its line from /var/lib/nethub/known_hosts or turn off Settings -> Polling -> "
                          "'Verify SSH host keys'.")
    except errs as e:
        modern_err = e
    try:
        c.close()
    except Exception:
        pass
    if legacy is False or not LEGACY_RE.search(str(modern_err)):
        raise DriverError(f"SSH {host}: {modern_err}")
    try:                         # the switch refused every modern algorithm: retry with the old ones
        c = _legacy_connect(pm, host, port, username, password, pkey, timeout, verify_hostkey)
    except DriverError:
        raise
    except errs as e:
        raise DriverError(f"SSH {host}: {modern_err}; retry with legacy algorithms also failed: {e}")
    _LEGACY_HOSTS.add(key)
    return c


def connect_from(driver, default_port=22):
    cr = driver.cred
    if not cr.get("username"):
        raise DriverError(f"SSH {driver.host}: no SSH login configured. Assign a credential with a username and password "
                          "to this device (Device -> Edit -> Credential, or Settings -> Credentials).")
    if cr.get("password") is None and not cr.get("ssh_key"):
        cr = dict(cr, password="")     # switches shipped with a blank admin password (Quanta, Delta, Netgear)
    return ssh_client(driver.host, driver.vars.get("ssh_port") or cr.get("ssh_port") or default_port,
                      cr.get("username", ""), cr.get("password"), cr.get("ssh_key"),
                      verify_hostkey=bool(driver.vars.get("verify_hostkey", driver.settings.get("ssh_verify_hostkeys", True))),
                      legacy=driver.vars.get("ssh_legacy"))


class CliSession:
    """Drive an interactive network-OS shell and return clean output per command."""

    def __init__(self, client, username=None, password=None, enable=None, timeout=20):
        self.client, self.timeout = client, timeout
        self.chan = client.invoke_shell(width=250, height=1000)
        self.chan.settimeout(1)
        self.username, self.password, self.enable = username, password, enable
        self.last_prompt = ""
        banner = self._read(timeout=8, login=True)
        if banner.rstrip().endswith(">"):      # user-EXEC prompt: config commands need privileged mode
            self.send("enable", expect_pw=self.enable or self.password or "")

    def _read(self, timeout=None, login=False):
        buf, end, last = "", time.time() + (timeout or self.timeout), None
        while time.time() < end:
            try:
                d = self.chan.recv(65535).decode("utf-8", "replace")
                if not d:
                    break
            except socket.timeout:
                d = ""
            except Exception:
                break
            if d:
                buf += ANSI.sub("", d)
                last = time.time()
                tail = buf[-120:]
                if MORE.search(tail):
                    buf = MORE.sub("", buf)
                    self.chan.send(" ")
                    continue
                if login and re.search(r"(?i)press any key to continue\s*$", tail):      # ArubaOS-Switch / ProCurve splash screen
                    buf = re.sub(r"(?i)press any key to continue", "", buf)
                    self.chan.send("\n")
                    continue
                if login and re.search(r"(?i)(user ?name|login|user)\s*:\s*$", tail) and self.username:
                    self.chan.send(self.username + "\n"); continue
                if re.search(r"(?i)password\s*:\s*$", tail) and (self.password or self.enable):
                    self.chan.send((self.password or self.enable) + "\n"); continue
                if CONFIRM.search(tail):
                    self.chan.send("y\n"); continue
            if last and time.time() - last > 0.35 and PROMPT.search(buf.split("\n")[-1] or ""):
                break
        return buf

    def send(self, cmd, expect_pw=None):
        self.chan.send(cmd + "\n")
        if expect_pw is not None:
            time.sleep(0.4)
            self.chan.send(expect_pw + "\n")
        out = self._read()
        lines = out.split("\n")
        if lines and lines[0].strip().endswith(cmd.strip()):
            lines = lines[1:]                       # drop command echo
        if lines and PROMPT.search(lines[-1]):
            self.last_prompt = lines[-1].strip()
            lines = lines[:-1]                      # drop trailing prompt
        return "\n".join(lines).strip("\n")

    def close(self):
        try:
            self.client.close()
        except Exception:
            pass


class CliDriver(Driver):
    """Base for Cisco-style shells. Every command below can be overridden per device through
    device vars (e.g. {"cli_save_cmd": "copy running-config startup-config"})."""
    capabilities = {"snmp", "interfaces", "backup", "push", "vlans", "clients", "snmp_setup", "neighbors", "lldp_setup"}
    snmp_ro = "ro"          # keyword for a read-only community
    snmp_quote = False      # FASTPATH-style CLIs want quotes around free text
    snmp_v3 = False         # v3 user/group syntax is only implemented for IOS-style CLIs
    paging = ["terminal length 0"]
    show_config = "show running-config"
    config_enter = ["configure terminal"]
    config_exit = ["end"]
    save_cmd = "write memory"
    version_cmd = "show version"
    volatile = (r"^Building configuration", r"^Current configuration", r"^! ?Last configuration change",
                r"^! ?NVRAM config last updated", r"^! ?No configuration change", r"^!Time:",
                r"^ntp clock-period", r"^Using \d+ out of")

    def session(self):
        cr = self.cred
        if not cr.get("username"):
            raise DriverError("SSH credentials required")
        s = CliSession(connect_from(self), cr.get("username"), cr.get("password"), cr.get("enable"))
        for p in self.opt("paging", self.paging):
            s.send(p)
        return s

    def identify(self):
        info = super().identify() if self.has_snmp() else {}
        return info

    vlan_rename_style = "ios"    # "ios": vlan N / name X.  "fastpath": vlan database / vlan name N X

    def vlan_rename_lines(self, vid, name):
        custom = self.vars.get("cli_vlan_rename_lines")      # per-device override, {vid} and {name} are filled in
        if custom:
            if not isinstance(custom, list):
                raise DriverError("cli_vlan_rename_lines must be a list of command strings")
            return [str(c).format(vid=int(vid), name=name) for c in custom]
        if self.vlan_rename_style == "aruba_os":
            return [f"vlan {int(vid)} name {name}"]
        if self.vlan_rename_style == "fastpath":
            return ["vlan database", f"vlan name {int(vid)} {name}", "exit"]
        return [f"vlan {int(vid)}", f"name {name}", "exit"]

    def vlan_rename(self, vid, name):
        return self.push(self.vlan_rename_lines(vid, name), save=True)

    lldp_lines = None            # (enable line, disable line); None = no safe default, set device var cli_lldp_lines

    def lldp_plan(self, enable=True):
        custom = self.vars.get("cli_lldp_lines")           # per-device override: {"enable": [...], "disable": [...]} or a list for enable
        if custom:
            if isinstance(custom, dict):
                custom = custom.get("enable" if enable else "disable")
            if not isinstance(custom, list) or not custom:
                raise DriverError("cli_lldp_lines must be a list of command strings (or {\"enable\": [...], \"disable\": [...]})")
            return [str(c) for c in custom]
        if not self.lldp_lines:
            raise DriverError(f"{self.label}: no built-in LLDP command for this firmware (LLDP is usually already on by default). "
                              'Set device var cli_lldp_lines, e.g. {"enable": ["lldp transmit"], "disable": ["no lldp transmit"]}, after checking "lldp ?" on the switch.')
        return [self.lldp_lines[0 if enable else 1]]

    def lldp_apply(self, enable=True, save=True):
        return self.push(self.lldp_plan(enable), save=save)

    feature_templates = {}       # key -> (set line, remove line or None); '{value}' is replaced. Only where the syntax is well known.

    def _feature_override(self, key):
        o = self.vars.get("cli_feature_lines")           # {"ntp": ["ntp server {value}"], "ntp_remove": ["no ntp server {value}"]}
        v = o.get(key) if isinstance(o, dict) else None
        if v is None:
            return None
        if not isinstance(v, list) or not v or not all(isinstance(x, str) and x.strip() for x in v):
            raise DriverError("cli_feature_lines entries must be non-empty lists of command strings")
        return v

    def feature_support(self, key):
        if self._feature_override(key) or self._feature_override(key + "_remove"):
            return "override"
        return "builtin" if key in self.feature_templates else "none"

    def feature_lines(self, key, value, mode="set"):
        tpl = self._feature_override(key if mode == "set" else key + "_remove")
        if tpl is None and mode == "set" or (tpl is None and not self._feature_override(key)):
            built = self.feature_templates.get(key)
            tpl = [built[0 if mode == "set" else 1]] if built and built[0 if mode == "set" else 1] else None
        if not tpl:
            raise DriverError(f"{self.label}: no command known for {key} ({mode}). Set device variable cli_feature_lines, e.g. "
                              '{"%s": ["<command with {value}>"]}' % (key if mode == "set" else key + "_remove"))
        return [t.replace("{value}", value) for t in tpl]

    def snmp_plan(self, spec):
        custom = self.vars.get("cli_snmp_lines")        # per-device override for unusual firmware
        fields = {"community": spec.get("community", ""), "location": spec.get("location", ""),
                  "contact": spec.get("contact", ""), "user": spec.get("user", ""),
                  "auth_pass": spec.get("auth_pass", ""), "priv_pass": spec.get("priv_pass", "")}
        if custom:
            if not isinstance(custom, list):
                raise DriverError("cli_snmp_lines must be a list of command strings")
            return [str(c).format(**fields) for c in custom]
        q = (lambda t: f'"{t}"') if self.snmp_quote else (lambda t: t)
        lines = []
        if spec["version"] == "3":
            if not self.snmp_v3:
                raise DriverError(f"{self.label}: automatic SNMPv3 setup is not supported here - use v2c, or set "
                                  "cli_snmp_lines in the device variables")
            lvl = "priv" if spec.get("priv_pass") else "auth"
            lines += [f"snmp-server group NETHUB v3 {lvl}",
                      f"snmp-server user {spec['user']} NETHUB v3 auth sha {spec['auth_pass']}" +
                      (f" priv aes 128 {spec['priv_pass']}" if spec.get("priv_pass") else "")]
        else:
            lines.append(f"snmp-server community {spec['community']} {self.snmp_ro}")
        if spec.get("location"):
            lines.append(f"snmp-server location {q(spec['location'])}")
        if spec.get("contact"):
            lines.append(f"snmp-server contact {q(spec['contact'])}")
        return lines

    def get_config(self):
        s = self.session()
        try:
            return self.normalize(s.send(self.opt("show_config", self.show_config)))
        finally:
            s.close()

    CONFIG_ALTERNATIVES = (["configure terminal"], ["configure"], ["config"], ["conf t"], ["configure", "terminal"])

    def _enter_config(self, s):
        """Use the configured way into config mode; with no per-device override, try the usual dialects."""
        custom = self.vars.get("cli_config_enter")
        tries = [custom] if custom else [self.config_enter] + [a for a in self.CONFIG_ALTERNATIVES if a != self.config_enter]
        last = ""
        for cmds in tries:
            ok = True
            for c in cmds:
                out = s.send(c)
                if ERRORS.search(out):
                    ok, last = False, f"{c!r}: {out.strip()[:120]}"
                    break
            if ok:
                if cmds != self.config_enter:
                    self.vars["_cfg_enter_used"] = cmds
                return
        raise DriverError(f"could not enter configuration mode (last try {last}). Prompt was {s.last_prompt!r}. "
                          "The login may lack privilege (set an 'enable' password in the credential), or this firmware "
                          'uses another command: set device var cli_config_enter, e.g. ["configure"].')

    def push(self, lines, save=True):
        s = self.session()
        log, errs = [], []
        try:
            self._enter_config(s)
            for ln in lines:
                out = s.send(ln)
                log.append(f"{ln}\n{out}".rstrip())
                if ERRORS.search(out):
                    errs.append(f"{ln!r}: {out.strip()[:200]}")
            for c in self.opt("config_exit", self.config_exit):
                s.send(c)
            if errs:
                raise DriverError("device rejected commands (NOT saved):\n" + "\n".join(errs))
            if save and self.opt("save_cmd", self.save_cmd):
                log.append(s.send(self.opt("save_cmd", self.save_cmd)))
            return "\n".join(log)
        finally:
            s.close()
