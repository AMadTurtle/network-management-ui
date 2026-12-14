import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from nethub import drivers
from nethub.drivers import cli
from nethub.drivers.vendors_cli import ArubaOS, ArubaCX
bad = 0
def check(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
check("registered", drivers.get("aruba_os") is ArubaOS and drivers.get("aruba_cx") is ArubaCX)
mk = lambda C, v=None: C({"host": "h", "vars": v or {}}, {}, {})
spec = {"version": "2c", "community": "abcd1234abcd1234", "location": "HQ rack 4", "contact": "netops"}
check("aruba os snmp plan", mk(ArubaOS).snmp_plan(spec) == ['snmp-server community "abcd1234abcd1234" operator unrestricted', 'snmp-server location "HQ rack 4"', 'snmp-server contact "netops"'])
check("aruba cx snmp plan", mk(ArubaCX).snmp_plan(spec) == ["snmp-server vrf default", "snmp-server community abcd1234abcd1234", 'snmp-server system-location "HQ rack 4"', 'snmp-server system-contact "netops"'])
check("aruba cx vrf var", mk(ArubaCX, {"snmp_vrf": "mgmt"}).snmp_plan(spec)[0] == "snmp-server vrf mgmt")
try: mk(ArubaCX, {"snmp_vrf": "x; reload"}).snmp_plan(spec); check("vrf injection refused", False)
except drivers.DriverError: check("vrf injection refused", True)
try: mk(ArubaOS).snmp_plan(dict(spec, version="3")); check("v3 unsupported message", False)
except drivers.DriverError as e: check("v3 unsupported message", "v3" in str(e) or "SNMPv3" in str(e))
check("custom lines override", mk(ArubaOS, {"cli_snmp_lines": ["snmp-server community {community} operator"]}).snmp_plan(spec) == ["snmp-server community abcd1234abcd1234 operator"])
check("vlan rename lines", mk(ArubaOS).vlan_rename_lines(20, "voice") == ["vlan 20 name voice"] and mk(ArubaCX).vlan_rename_lines(20, "voice") == ["vlan 20", "name voice", "exit"])
check("config/paging", mk(ArubaOS).config_enter == ["configure"] and mk(ArubaOS).paging == ["no page"] and mk(ArubaCX).config_enter == ["configure terminal"] and mk(ArubaCX).paging == ["no page"])
check("detect by sysdescr", ArubaOS.matches("ProCurve J9772A Switch 2530-48G-PoEP") and ArubaOS.matches("Aruba JL256A 2930F-48G-4SFP+, revision WC.16.11") is False
      and ArubaCX.matches("Aruba JL675A 6100 48G CL4 4SFP+ Switch, ArubaOS-CX FL.10.10") and ArubaOS.matches("", "1.3.6.1.4.1.11.2.3.7.11.171") and ArubaCX.matches("", "1.3.6.1.4.1.47196.4.1.1.1.1"))

# "Press any key to continue" splash screen on ArubaOS-Switch SSH logins
class Chan:
    def __init__(s, script): s.script, s.sent, s.i = script, [], 0
    def settimeout(s, t): pass
    def send(s, d): s.sent.append(d)
    def recv(s, n):
        if s.i < len(s.script):
            s.i += 1; return s.script[s.i - 1].encode()
        import socket; raise socket.timeout()
class Client:
    def __init__(s, ch): s.ch = ch
    def invoke_shell(s, **kw): return s.ch
    def close(s): pass
ch = Chan(["\r\nHP-2530-24G\r\nPress any key to continue", "\r\nHP-2530-24G# "])
sess = cli.CliSession(Client(ch), "admin", "pw")
check("press-any-key answered", "\n" in ch.sent)
print("ALL PASS" if not bad else f"{bad} FAILED"); sys.exit(bool(bad))
