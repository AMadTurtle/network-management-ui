import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from nethub.drivers import unifi
from nethub.drivers.unifi import UnifiController, DriverError

class R:
    def __init__(s, code, hdr=None, data=None): s.status_code, s.headers, s._d = code, hdr or {}, data
    def json(s): return {"data": s._d or []}
LOGINS, GETS = [], []
class Sess:
    table = {}; getcode = 200
    def __init__(s): s.headers = {}; s.verify = False
    def post(s, url, json=None, timeout=0): LOGINS.append(url); return R(Sess.table.get(url, 404), {"X-CSRF-Token": "t"})
    def get(s, url, timeout=0): GETS.append(url); return R(Sess.getcode, data=[{"name": "ap", "mac": "m", "model": "U6", "state": 1}])
unifi.requests.Session = Sess
def mk(table, vars_=None, cred=None, settings=None):
    unifi._SESSIONS.clear(); unifi._COOL.clear(); LOGINS.clear(); GETS.clear(); Sess.table, Sess.getcode = table, 200
    return UnifiController({"host": "h", "vars": vars_ or {}}, cred or {"username": "u", "password": "p"}, settings)
OS = {"https://h:443/api/auth/login": 200}

d = mk(OS); s = d._s(); assert d.prefix == "/proxy/network" and d.base.endswith(":443")
d = mk({"https://h:8443/api/login": 200}); d._s(); assert d.prefix == "" and d.base.endswith(":8443")
for table, frag in (({}, "tried"), ({"https://h:443/api/auth/login": 401}, "LOCAL admin")):
    try: mk(table)._s(); assert False
    except DriverError as e: assert frag in str(e), str(e)
try: mk({}, cred={"x": 1})._s(); assert False
except DriverError as e: assert "username and password" in str(e)
assert mk(OS)._s().verify is False
d = mk(OS, settings={"verify_tls": True}); assert d._s().verify is True
d.vars = {"verify_tls": False}; unifi._SESSIONS.clear(); assert d._s().verify is False

# --- the 429 bug: one login per poll cycle, and reuse across polls ---
d = mk(OS)
d.identify(); d.extra_checks(); d.inventory()
assert len(LOGINS) == 1 and len(GETS) == 1, (LOGINS, GETS)          # identify+checks share one login and one fetch
d2 = UnifiController({"host": "h", "vars": {}}, {"username": "u", "password": "p"}, {})   # next poll = new instance
d2.identify(); d2.extra_checks()
assert len(LOGINS) == 1, "session must be reused across polls"
# expired session -> exactly one re-login
Sess.getcode = 401
orig = Sess.get; calls = []
def get401(s, url, timeout=0):
    calls.append(url); return R(401 if len(calls) == 1 else 200, data=[])
Sess.get = get401
d3 = UnifiController({"host": "h", "vars": {}}, {"username": "u", "password": "p"}, {}); d3._devs = None; d3._devices()
assert len(LOGINS) == 2, LOGINS
Sess.get = orig
# --- 429: cool-down, no hammering, no classic fallback ---
d = mk({"https://h:443/api/auth/login": 429})
try: d._s(); assert False
except DriverError as e: assert "429" in str(e)
n = len(LOGINS)
for _ in range(5):
    try: d._s(); assert False
    except DriverError as e: assert "paused" in str(e)
assert len(LOGINS) == n == 1, LOGINS                                  # 6 attempts, ONE request to the console
print("unifi driver PASS")
