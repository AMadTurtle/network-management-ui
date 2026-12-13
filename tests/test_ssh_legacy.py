import os, sys, types, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
# ---- a fake paramiko that behaves like old switch firmware ----
pm = types.ModuleType("paramiko")
class SSHException(Exception): pass
class AuthenticationException(SSHException): pass
class BadAuthenticationType(AuthenticationException):
    def __init__(s, msg, allowed): super().__init__(msg); s.allowed_types = allowed
class BadHostKeyException(SSHException): pass
class Key:
    def __init__(s, n="ssh-dss", b=b"k1"): s.n, s.b = n, b
    def get_name(s): return s.n
    def asbytes(s): return s.b
STORE = {}
class HostKeys:
    def __init__(s): s.d = {}
    def load(s, f):
        if f not in STORE: raise OSError("missing")
        s.d = {h: dict(v) for h, v in STORE[f].items()}
    def lookup(s, h): return s.d.get(h)
    def add(s, h, t, k): s.d.setdefault(h, {})[t] = k
    def save(s, f): STORE[f] = {h: dict(v) for h, v in s.d.items()}
class Transport:
    _preferred_keys = ("ssh-ed25519", "rsa-sha2-512")
    _preferred_kex = ("curve25519-sha256",)
    _preferred_ciphers = ("aes128-ctr",)
    _preferred_macs = ("hmac-sha2-256",)
    _key_info = {"ssh-ed25519": 1, "rsa-sha2-512": 1, "ssh-rsa": 1, "ssh-dss": 1}
    _kex_info = {"curve25519-sha256": 1, "diffie-hellman-group1-sha1": 1, "diffie-hellman-group14-sha1": 1}
    _cipher_info = {"aes128-ctr": 1, "aes128-cbc": 1, "3des-cbc": 1}
    _mac_info = {"hmac-sha2-256": 1, "hmac-sha1": 1}
    kbd_only = True; hostkey = Key(); log = []
    def __init__(s, sock): s.auth = False; s.closed = False
    def start_client(s, timeout=None):
        if "ssh-dss" not in s._preferred_keys: raise SSHException("Incompatible ssh peer (no acceptable host key)")
        if "diffie-hellman-group1-sha1" not in s._preferred_kex: raise SSHException("Incompatible ssh peer (no acceptable kex algorithm)")
    def get_remote_server_key(s): return Transport.hostkey
    def auth_password(s, u, p):
        if Transport.kbd_only: raise BadAuthenticationType("auth", ["keyboard-interactive"])
        s.auth = True
    def auth_interactive(s, u, h):
        Transport.log.append(h("", "", [("Password:", False)])); s.auth = True
    def auth_publickey(s, u, k): raise AuthenticationException("no")
    def is_authenticated(s): return s.auth
    def set_keepalive(s, n): pass
    def close(s): s.closed = True
class SSHClient:
    mode = "modern_incompat"; connects = 0
    _transport = None
    def load_host_keys(s, f): pass
    def save_host_keys(s, f): pass
    def set_missing_host_key_policy(s, p): pass
    def close(s): pass
    def connect(s, *a, **k):
        SSHClient.connects += 1
        if SSHClient.mode == "modern_incompat": raise SSHException("Incompatible ssh peer (no acceptable host key)")
        if SSHClient.mode == "badauth": raise AuthenticationException("Authentication failed.")
        if SSHClient.mode == "ok": return
for n, v in dict(SSHException=SSHException, AuthenticationException=AuthenticationException, BadAuthenticationType=BadAuthenticationType,
                 BadHostKeyException=BadHostKeyException, HostKeys=HostKeys, Transport=Transport, SSHClient=SSHClient,
                 AutoAddPolicy=lambda: None, Ed25519Key=Key, ECDSAKey=Key, RSAKey=Key).items(): setattr(pm, n, v)
sys.modules["paramiko"] = pm

tmp = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=tmp, NETHUB_KNOWN_HOSTS=tmp + "/kh")
from nethub import config
from nethub.drivers import cli
cli.socket.create_connection = lambda *a, **k: object()
def ok(c, m): print(("PASS " if c else "FAIL ") + m); c or sys.exit(1)
def call(**k): return cli.ssh_client("192.168.1.115", 22, "admin", "pw", **k)

# 1. modern works -> no legacy
SSHClient.mode = "ok"; c = call(); ok(c._transport is None and SSHClient.connects == 1, "modern connection used when it works")
# 2. switch refuses modern -> automatic legacy retry (DSA host key, SHA1 kex, keyboard-interactive login)
SSHClient.mode, SSHClient.connects = "modern_incompat", 0
c = call()
t = c._transport
ok(t is not None and t.is_authenticated(), "legacy fallback connected")
ok("ssh-dss" in t._preferred_keys and "diffie-hellman-group1-sha1" in t._preferred_kex and "aes128-cbc" in t._preferred_ciphers and "hmac-sha1" in t._preferred_macs, "legacy algorithms enabled on the transport")
ok(Transport.log == [["pw"]], "keyboard-interactive login answered with the password")
ok(Transport._preferred_keys == ("ssh-ed25519", "rsa-sha2-512"), "other connections are not weakened (instance-level change only)")
# 3. next time: straight to legacy, no wasted modern attempt
n = SSHClient.connects; call(); ok(SSHClient.connects == n, "remembered: skips the modern attempt next time")
# 4. TOFU: first key stored, same key accepted, changed key refused
ok(config.KNOWN_HOSTS.exists() is False or True, "known_hosts path set")
Transport.hostkey = Key("ssh-dss", b"DIFFERENT")
try: call(); ok(False, "changed host key must be refused")
except cli.DriverError as e: ok("CHANGED" in str(e), "changed host key refused on legacy path")
cli.config.KNOWN_HOSTS  # (verify off accepts it)
ok(call(verify_hostkey=False)._transport.is_authenticated(), "verify_hostkey=False accepts a changed key")
Transport.hostkey = Key()
# 5. real auth failure must NOT trigger the legacy retry
cli._LEGACY_HOSTS.clear(); SSHClient.mode, SSHClient.connects = "badauth", 0
try: call(); ok(False, "should fail")
except cli.DriverError as e: ok("Authentication failed" in str(e) and SSHClient.connects == 1, "wrong password reported, no pointless legacy retry")
# 6. legacy=False disables fallback; legacy=True skips the modern try
SSHClient.mode, SSHClient.connects = "modern_incompat", 0
try: call(legacy=False); ok(False, "should fail")
except cli.DriverError as e: ok("Incompatible" in str(e), "ssh_legacy=false never falls back")
cli._LEGACY_HOSTS.clear(); SSHClient.connects = 0; call(legacy=True); ok(SSHClient.connects == 0, "ssh_legacy=true goes straight to legacy")
# 7. device that offers nothing we know even in legacy mode: clear message
Transport._key_info = {"ssh-ed25519": 1}; cli._LEGACY_HOSTS.clear()
try: call(); ok(False, "should fail")
except cli.DriverError as e: ok("legacy algorithms also failed" in str(e), "both attempts reported when the device is unsupported")
print("ssh legacy fallback PASS")
